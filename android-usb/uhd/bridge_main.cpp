// SPDX-License-Identifier: GPL-3.0-or-later
#ifdef _MSC_VER
#define _SILENCE_NONFLOATING_COMPLEX_DEPRECATION_WARNING
#endif
//! Small UHD bridge for the SDR Scan B200mini backend.
//!
//! Usage:
//!   sdrscan-uhd-bridge --list
//!   sdrscan-uhd-bridge [--serial S] [--args "type=b200,..."]
//!                      [--rate HZ] [--freq HZ] [--gain DB]
//!                      [--antenna TX/RX|RX2] [--bandwidth HZ]
//!
//! On success prints `READY <control_port> <data_port>` (127.0.0.1) and then
//! serves:
//!   control: line commands -> `OK ...` / `ERR ...`
//!            PING, STATE, TUNE <hz>, RATE <hz>, GAIN <db>,
//!            BANDWIDTH <hz|auto>, ANTENNA <name>, QUIT
//!   data:    16-byte little-endian header "UHDB" + samples(u32) +
//!            flags(u32: bit0 overflow, bit1 fatal) + seq(u32), followed by
//!            samples * 4 bytes of interleaved int16 LE I/Q (sc16).

#ifdef _WIN32
#define NOMINMAX
#include <winsock2.h>
#include <ws2tcpip.h>
#include <windows.h>
using socket_t = SOCKET;
static constexpr socket_t kInvalidSocket = INVALID_SOCKET;
#else
#include <arpa/inet.h>
#include <netinet/in.h>
#include <sys/select.h>
#include <sys/socket.h>
#include <unistd.h>
using socket_t = int;
static constexpr socket_t kInvalidSocket = -1;
#endif

#include <uhd/device.hpp>
#include <uhd/types/device_addr.hpp>
#include <uhd/types/metadata.hpp>
#include <uhd/types/stream_cmd.hpp>
#include <uhd/types/tune_request.hpp>
#include <uhd/usrp/multi_usrp.hpp>
#include <uhd/version.hpp>

#include <algorithm>
#include <atomic>
#include <cctype>
#include <chrono>
#include <cmath>
#include <complex>
#include <cstdint>
#include <cstdlib>
#include <cstring>
#include <filesystem>
#include <iostream>
#include <memory>
#include <mutex>
#include <sstream>
#include <stdexcept>
#include <string>
#include <thread>
#include <unordered_map>
#include <unordered_set>
#include <vector>

namespace fs = std::filesystem;

namespace {

#ifdef _WIN32
// WinUSB without RAW_IO sends one bulk-IN read at a time, capping B200 rates
// at ~20-25 MS/s (Ettus issue #960 / PR #961).  UHD 4.11 does not enable
// RAW_IO itself, so hook UHD's libusb_submit_transfer calls: enable RAW_IO on
// receive endpoints and round each receive buffer up to a 1024-byte packet
// boundary (using a shadow buffer; UHD keeps its original buffer size).
namespace winusb_raw_io {
struct Transfer {
    void* dev_handle;
    uint8_t flags;
    unsigned char endpoint;
    unsigned char type;
    unsigned int timeout;
    int status;
    int length;
    int actual_length;
    void(__stdcall* callback)(Transfer*);
    void* user_data;
    unsigned char* buffer;
    int num_iso_packets;
};

using SubmitFn = int(__stdcall*)(Transfer*);
using SupportsFn = int(__stdcall*)(void*, unsigned char);
using SetRawFn = int(__stdcall*)(void*, unsigned char, int);
using MaxRawFn = int(__stdcall*)(void*, unsigned char);

struct State {
    unsigned char* shadow = nullptr;
    size_t shadow_cap = 0;
    unsigned char* orig_buffer = nullptr;
    int orig_len = 0;
    void(__stdcall* orig_cb)(Transfer*) = nullptr;
    bool active = false;
};

SubmitFn g_submit = nullptr;
SupportsFn g_supports = nullptr;
SetRawFn g_set_raw = nullptr;
MaxRawFn g_max_raw = nullptr;
std::mutex g_lock;
std::unordered_map<Transfer*, State> g_states;
std::unordered_set<void*> g_raw_handles;

void enable_raw(Transfer* t, size_t rounded) {
    if (!t || !t->dev_handle || !g_supports || !g_set_raw) return;
    {
        std::lock_guard<std::mutex> lk(g_lock);
        if (g_raw_handles.count(t->dev_handle)) return;
    }
    if (g_supports(t->dev_handle, t->endpoint) != 1) return;
    int max_raw = 0;
    if (g_max_raw) max_raw = g_max_raw(t->dev_handle, t->endpoint);
    if (g_set_raw(t->dev_handle, t->endpoint, 1) != 0) return;
    {
        std::lock_guard<std::mutex> lk(g_lock);
        g_raw_handles.insert(t->dev_handle);
    }
    std::cerr << "[uhd-bridge] WinUSB RAW_IO enabled on endpoint 0x" << std::hex
              << static_cast<int>(t->endpoint) << std::dec << " (xfer " << rounded
              << " B, max " << max_raw << " B)\n";
}

void __stdcall raw_callback(Transfer* t) {
    void(__stdcall* orig_cb)(Transfer*) = nullptr;
    if (t) {
        std::lock_guard<std::mutex> lk(g_lock);
        auto it = g_states.find(t);
        if (it != g_states.end() && it->second.active) {
            State& st = it->second;
            // Keep t->buffer pointing at the page-aligned shadow buffer: UHD
            // reads the received bytes directly from it, and the original
            // UHD pool buffer (frame_size, not rounded) is too small.
            t->length = st.orig_len;
            t->callback = st.orig_cb;
            orig_cb = st.orig_cb;
            st.active = false;
        }
    }
    if (orig_cb) orig_cb(t);
}

int __stdcall submit_hook(Transfer* t) {
    SubmitFn orig_submit = g_submit;
    if (!orig_submit) return -1;
    if (!t) return orig_submit(t);
    bool modified = false;
    bool raw_enabled = false;
    if (t->dev_handle && (t->endpoint & 0x80) && t->buffer && t->length > 0
        && t->type == 2) {
        const size_t len = static_cast<size_t>(t->length);
        const size_t rounded = (len + 1023u) & ~static_cast<size_t>(1023u);
        if (rounded > len) {
            enable_raw(t, rounded);
            {
                std::lock_guard<std::mutex> lk(g_lock);
                raw_enabled = g_raw_handles.count(t->dev_handle) > 0;
            }
            if (raw_enabled) {
                State* st = nullptr;
                bool have_shadow = false;
                {
                    std::lock_guard<std::mutex> lk(g_lock);
                    st = &g_states[t];
                    if (st->shadow_cap < rounded) {
                        void* mem = VirtualAlloc(nullptr, rounded,
                            MEM_COMMIT | MEM_RESERVE, PAGE_READWRITE);
                        if (mem) {
                            if (st->shadow) VirtualFree(st->shadow, 0, MEM_RELEASE);
                            st->shadow = static_cast<unsigned char*>(mem);
                            st->shadow_cap = rounded;
                        }
                    }
                    if (st->shadow && t->buffer != st->shadow) {
                        st->orig_buffer = t->buffer;
                    }
                    if (t->callback != &raw_callback) st->orig_cb = t->callback;
                    st->orig_len = t->length;
                    st->active = st->shadow != nullptr;
                    have_shadow = st->active;
                }
                if (have_shadow) {
                    t->buffer = st->shadow;
                    t->length = static_cast<int>(rounded);
                    t->callback = &raw_callback;
                    modified = true;
                }
            }
        }
    }
    int rc = orig_submit(t);
    if (rc != 0 && modified) {
        {
            std::lock_guard<std::mutex> lk(g_lock);
            auto it = g_states.find(t);
            if (it != g_states.end() && it->second.active) {
                State& st = it->second;
                t->buffer = st.orig_buffer;
                t->length = st.orig_len;
                t->callback = st.orig_cb;
                st.active = false;
            }
        }
        if (raw_enabled && t->dev_handle) {
            // RAW_IO unavailable/rejected: fall back to normal WinUSB mode.
            {
                std::lock_guard<std::mutex> lk(g_lock);
                g_raw_handles.erase(t->dev_handle);
            }
            if (g_set_raw) g_set_raw(t->dev_handle, t->endpoint, 0);
        }
        return orig_submit(t);
    }
    return rc;
}

void install() {
    if (g_submit) return;
    HMODULE uhd = GetModuleHandleW(L"uhd.dll");
    HMODULE lib = GetModuleHandleW(L"libusb-1.0.dll");
    if (!uhd || !lib) return;
    g_supports =
        reinterpret_cast<SupportsFn>(reinterpret_cast<void*>(
            GetProcAddress(lib, "libusb_endpoint_supports_raw_io")));
    g_set_raw = reinterpret_cast<SetRawFn>(reinterpret_cast<void*>(
        GetProcAddress(lib, "libusb_endpoint_set_raw_io")));
    g_max_raw = reinterpret_cast<MaxRawFn>(reinterpret_cast<void*>(
        GetProcAddress(lib, "libusb_get_max_raw_io_transfer_size")));
    if (!g_supports || !g_set_raw) return;

    auto* dos = reinterpret_cast<IMAGE_DOS_HEADER*>(uhd);
    if (dos->e_magic != IMAGE_DOS_SIGNATURE) return;
    auto* nt = reinterpret_cast<IMAGE_NT_HEADERS*>(
        reinterpret_cast<unsigned char*>(uhd) + dos->e_lfanew);
    if (nt->Signature != IMAGE_NT_SIGNATURE) return;
    const auto& dir = nt->OptionalHeader.DataDirectory[IMAGE_DIRECTORY_ENTRY_IMPORT];
    if (!dir.VirtualAddress || !dir.Size) return;
    auto* imp = reinterpret_cast<IMAGE_IMPORT_DESCRIPTOR*>(
        reinterpret_cast<unsigned char*>(uhd) + dir.VirtualAddress);
    for (; imp->Name; ++imp) {
        const char* dll =
            reinterpret_cast<const char*>(reinterpret_cast<unsigned char*>(uhd) + imp->Name);
        if (!dll || _stricmp(dll, "libusb-1.0.dll") != 0) continue;
        const DWORD int_rva = imp->OriginalFirstThunk ? imp->OriginalFirstThunk : imp->FirstThunk;
        auto* thunk = reinterpret_cast<IMAGE_THUNK_DATA*>(
            reinterpret_cast<unsigned char*>(uhd) + int_rva);
        auto* iat = reinterpret_cast<IMAGE_THUNK_DATA*>(
            reinterpret_cast<unsigned char*>(uhd) + imp->FirstThunk);
        for (; thunk->u1.AddressOfData; ++thunk, ++iat) {
            if (IMAGE_SNAP_BY_ORDINAL(thunk->u1.Ordinal)) continue;
            auto* by_name = reinterpret_cast<IMAGE_IMPORT_BY_NAME*>(
                reinterpret_cast<unsigned char*>(uhd) + thunk->u1.AddressOfData);
            if (std::strcmp(reinterpret_cast<const char*>(by_name->Name),
                    "libusb_submit_transfer")
                != 0) {
                continue;
            }
            g_submit = reinterpret_cast<SubmitFn>(
                reinterpret_cast<void*>(iat->u1.Function));
            DWORD old_protect = 0;
            if (VirtualProtect(&iat->u1.Function, sizeof(void*),
                    PAGE_READWRITE, &old_protect)) {
                iat->u1.Function =
                    reinterpret_cast<ULONG_PTR>(reinterpret_cast<void*>(&submit_hook));
                DWORD unused = 0;
                VirtualProtect(&iat->u1.Function, sizeof(void*),
                    old_protect, &unused);
            }
            return;
        }
    }
}
} // namespace winusb_raw_io
#endif

struct Options {
    bool list = false;
    std::string serial;
    std::string args;
    std::string antenna;
    double rate = 8000000.0;
    double freq = 100000000.0;
    double gain = 40.0;
    double bandwidth = 0.0;
    std::string otw_format = "sc16";
    std::string clock_source;
    std::string time_source;
    int ctrl_port = 0;
    int data_port = 0;
};

void close_socket(socket_t s) {
    if (s == kInvalidSocket) return;
#ifdef _WIN32
    closesocket(s);
#else
    close(s);
#endif
}

fs::path executable_dir() {
#ifdef _WIN32
    std::vector<wchar_t> buf(32768);
    DWORD len = GetModuleFileNameW(nullptr, buf.data(), static_cast<DWORD>(buf.size()));
    if (len == 0 || len >= buf.size()) return fs::current_path();
    return fs::path(std::wstring(buf.data(), len)).parent_path();
#else
    std::error_code ec;
    auto p = fs::read_symlink("/proc/self/exe", ec);
    if (ec) return fs::current_path();
    return p.parent_path();
#endif
}

void configure_images_dir() {
    std::error_code ec;
    auto dir = executable_dir() / "uhd-images";
    // Prefer the images bundled with the server/bridge even when a machine
    // wide UHD_IMAGES_DIR points at a system UHD install that lacks the B200
    // firmware/FPGA files.
    if (fs::is_directory(dir, ec) && fs::is_regular_file(dir / "usrp_b200_fw.hex", ec)) {
#ifdef _WIN32
        _putenv_s("UHD_IMAGES_DIR", dir.string().c_str());
#else
        setenv("UHD_IMAGES_DIR", dir.string().c_str(), 1);
#endif
        return;
    }
    const char* existing = std::getenv("UHD_IMAGES_DIR");
    if (existing && *existing) return;
#ifdef _WIN32
    _putenv_s("UHD_IMAGES_DIR", dir.string().c_str());
#else
    setenv("UHD_IMAGES_DIR", dir.string().c_str(), 0);
#endif
}

Options parse_options(int argc, char** argv) {
    Options opt;
    bool otw_explicit = false;
    bool clock_explicit = false;
    bool time_explicit = false;
    for (int i = 1; i < argc; ++i) {
        std::string arg = argv[i];
        auto next = [&](const char* name) -> std::string {
            if (i + 1 >= argc) throw std::runtime_error(std::string("missing value for ") + name);
            return argv[++i];
        };
        if (arg == "--list") opt.list = true;
        else if (arg == "--ctrl-port") opt.ctrl_port = std::stoi(next("--ctrl-port"));
        else if (arg == "--data-port") opt.data_port = std::stoi(next("--data-port"));
        else if (arg == "--serial") opt.serial = next("--serial");
        else if (arg == "--args") opt.args = next("--args");
        else if (arg == "--antenna") opt.antenna = next("--antenna");
        else if (arg == "--rate") opt.rate = std::stod(next("--rate"));
        else if (arg == "--freq") opt.freq = std::stod(next("--freq"));
        else if (arg == "--gain") opt.gain = std::stod(next("--gain"));
        else if (arg == "--bandwidth") opt.bandwidth = std::stod(next("--bandwidth"));
        else if (arg == "--otw-format" || arg == "--wirefmt") {
            opt.otw_format = next(arg.c_str());
            otw_explicit = true;
        }
        else if (arg == "--clock-source") {
            opt.clock_source = next("--clock-source");
            clock_explicit = true;
        }
        else if (arg == "--time-source") {
            opt.time_source = next("--time-source");
            time_explicit = true;
        }
        else if (arg == "--help" || arg == "-h") {
            std::cout << "sdrscan-uhd-bridge [--list] [--serial S] [--args ARGS] "
                         "[--rate HZ] [--freq HZ] [--gain DB] [--antenna NAME] "
                         "[--bandwidth HZ] [--otw-format sc16|sc12|sc8] "
                         "[--clock-source internal|external] [--time-source internal|external]\n";
            std::exit(0);
        } else {
            throw std::runtime_error("unknown option: " + arg);
        }
    }
    // UHD stream format can be supplied in b200_args (otw_format=sc8) or
    // with --otw-format.  It is a stream setting, not a device address, so
    // strip it before passing the device args to UHD.
    if (!opt.args.empty()) {
        std::string kept;
        size_t start = 0;
        while (start <= opt.args.size()) {
            size_t comma = opt.args.find(',', start);
            std::string token = opt.args.substr(start,
                comma == std::string::npos ? std::string::npos : comma - start);
            size_t a = token.find_first_not_of(" \t");
            size_t b = token.find_last_not_of(" \t");
            token = (a == std::string::npos) ? std::string() : token.substr(a, b - a + 1);
            std::string low = token;
            for (auto& c : low) c = static_cast<char>(std::tolower(static_cast<unsigned char>(c)));
            if (low.rfind("otw_format=", 0) == 0) {
                if (!otw_explicit) opt.otw_format = token.substr(11);
            } else if (low.rfind("clock_source=", 0) == 0) {
                if (!clock_explicit) opt.clock_source = token.substr(13);
            } else if (low.rfind("time_source=", 0) == 0) {
                if (!time_explicit) opt.time_source = token.substr(12);
            } else if (low.rfind("recv_frame_size=", 0) == 0) {
                // UHD's B200 transport clamps recv_frame_size to 16360 and logs
                // a warning for larger values.  Normalize it here so the
                // common 16384 setting is accepted quietly.
                std::string value = token.substr(16);
                try {
                    int size = std::stoi(value);
                    if (size > 16360) token = "recv_frame_size=16360";
                } catch (const std::exception&) {
                }
                if (!kept.empty()) kept += ',';
                kept += token;
            } else if (!token.empty()) {
                if (!kept.empty()) kept += ',';
                kept += token;
            }
            if (comma == std::string::npos) break;
            start = comma + 1;
        }
        opt.args = kept;
    }
    for (auto& c : opt.otw_format) c = static_cast<char>(std::tolower(static_cast<unsigned char>(c)));
    if (opt.otw_format.empty()) opt.otw_format = "sc16";
    if (opt.otw_format != "sc16" && opt.otw_format != "sc12" && opt.otw_format != "sc8") {
        throw std::runtime_error("unsupported otw_format: " + opt.otw_format +
                                 " (expected sc16, sc12 or sc8)");
    }
    for (auto& c : opt.clock_source) c = static_cast<char>(std::tolower(static_cast<unsigned char>(c)));
    for (auto& c : opt.time_source) c = static_cast<char>(std::tolower(static_cast<unsigned char>(c)));
    return opt;
}

std::string make_device_args(const Options& opt) {
    std::string args = opt.args.empty() ? "type=b200" : opt.args;
    if (args.find("type=") == std::string::npos) args += ",type=b200";
    if (!opt.serial.empty()) {
        if (args.find("serial=") == std::string::npos) args += ",serial=" + opt.serial;
    }
    return args;
}

int run_list(const Options& opt) {
    uhd::device_addr_t hint(make_device_args(opt));
    auto addrs = uhd::device::find(hint, uhd::device::USRP);
    for (const auto& addr : addrs) {
        std::string serial = addr.get("serial", "");
        std::string product = addr.get("product", "");
        std::string name = addr.get("name", "");
        if (product.empty()) product = name.empty() ? "USRP" : name;
        if (name.empty()) name = product;
        std::cout << serial << '\t' << product << '\t' << name << '\n';
    }
    return 0;
}

bool make_listener(socket_t& out, uint16_t& port, uint16_t requested = 0) {
    socket_t s = ::socket(AF_INET, SOCK_STREAM, IPPROTO_TCP);
    if (s == kInvalidSocket) return false;
    int yes = 1;
    setsockopt(s, SOL_SOCKET, SO_REUSEADDR, reinterpret_cast<const char*>(&yes), sizeof(yes));
    sockaddr_in addr{};
    addr.sin_family = AF_INET;
    addr.sin_addr.s_addr = htonl(INADDR_LOOPBACK);
    addr.sin_port = htons(requested);
    if (::bind(s, reinterpret_cast<sockaddr*>(&addr), sizeof(addr)) != 0) {
        close_socket(s);
        return false;
    }
    if (::listen(s, 1) != 0) {
        close_socket(s);
        return false;
    }
    sockaddr_in bound{};
#ifdef _WIN32
    int len = sizeof(bound);
#else
    socklen_t len = sizeof(bound);
#endif
    if (getsockname(s, reinterpret_cast<sockaddr*>(&bound), &len) != 0) {
        close_socket(s);
        return false;
    }
    port = ntohs(bound.sin_port);
    out = s;
    return true;
}

socket_t accept_with_timeout(socket_t listener, int timeout_ms) {
    for (int waited = 0; waited < timeout_ms; waited += 100) {
        fd_set readfds;
        FD_ZERO(&readfds);
        FD_SET(listener, &readfds);
        timeval tv{0, 100000};
#ifdef _WIN32
        int rc = select(0, &readfds, nullptr, nullptr, &tv);
#else
        int rc = select(listener + 1, &readfds, nullptr, nullptr, &tv);
#endif
        if (rc > 0 && FD_ISSET(listener, &readfds)) {
            return ::accept(listener, nullptr, nullptr);
        }
    }
    return kInvalidSocket;
}

bool socket_readable(socket_t s) {
    fd_set readfds;
    FD_ZERO(&readfds);
    FD_SET(s, &readfds);
    timeval tv{0, 0};
#ifdef _WIN32
    return select(0, &readfds, nullptr, nullptr, &tv) > 0;
#else
    return select(s + 1, &readfds, nullptr, nullptr, &tv) > 0;
#endif
}

bool send_all(socket_t s, const void* data, size_t len) {
    const char* p = static_cast<const char*>(data);
    while (len > 0) {
#ifdef MSG_NOSIGNAL
        ssize_t n = ::send(s, p, len, MSG_NOSIGNAL);
#else
        int n = ::send(s, p, static_cast<int>(len), 0);
#endif
        if (n <= 0) return false;
        p += n;
        len -= static_cast<size_t>(n);
    }
    return true;
}

bool send_line(socket_t s, const std::string& line) {
    std::string out = line + "\n";
    return send_all(s, out.data(), out.size());
}

std::string format_double(double value, int precision = 3) {
    std::ostringstream os;
    os.setf(std::ios::fixed);
    os.precision(precision);
    os << value;
    return os.str();
}

void write_u32_le(unsigned char* dst, uint32_t value) {
    dst[0] = static_cast<unsigned char>(value & 0xFF);
    dst[1] = static_cast<unsigned char>((value >> 8) & 0xFF);
    dst[2] = static_cast<unsigned char>((value >> 16) & 0xFF);
    dst[3] = static_cast<unsigned char>((value >> 24) & 0xFF);
}

double parse_double(const std::string& text) {
    size_t used = 0;
    double value = std::stod(text, &used);
    if (used == 0 || !std::isfinite(value)) throw std::runtime_error("invalid number");
    return value;
}

int run_bridge(const Options& opt) {
#ifdef _WIN32
    winusb_raw_io::install();
#endif
    uhd::device_addr_t addr(make_device_args(opt));
    auto usrp = uhd::usrp::multi_usrp::make(addr);

    if (!opt.clock_source.empty()) usrp->set_clock_source(opt.clock_source);
    if (!opt.time_source.empty()) usrp->set_time_source(opt.time_source);

    usrp->set_rx_rate(opt.rate);
    double actual_rate = usrp->get_rx_rate();

    usrp->set_rx_freq(uhd::tune_request_t(opt.freq));
    double actual_freq = usrp->get_rx_freq();

    usrp->set_rx_gain(opt.gain);
    double actual_gain = usrp->get_rx_gain();

    if (!opt.antenna.empty()) usrp->set_rx_antenna(opt.antenna);
    std::string actual_antenna = usrp->get_rx_antenna();

    bool bandwidth_auto = true;
    double bandwidth_hz = 0.0;
    auto apply_bandwidth = [&](bool auto_mode, double requested) -> double {
        double target = auto_mode ? usrp->get_rx_rate() : requested;
        usrp->set_rx_bandwidth(target);
        double got = usrp->get_rx_bandwidth();
        bandwidth_auto = auto_mode;
        bandwidth_hz = got;
        return got;
    };
    try {
        if (opt.bandwidth > 0.0) {
            apply_bandwidth(false, opt.bandwidth);
        } else {
            apply_bandwidth(true, 0.0);
        }
    } catch (const std::exception& e) {
        bandwidth_auto = true;
        try {
            bandwidth_hz = usrp->get_rx_bandwidth();
        } catch (const std::exception&) {
            bandwidth_hz = 0.0;
        }
        std::cerr << "[uhd-bridge] bandwidth not applied: " << e.what() << '\n';
    }

    std::string serial = opt.serial;
    std::string product = "B200mini";
    try {
        auto info = usrp->get_usrp_rx_info(0);
        if (info.has_key("serial") && serial.empty()) serial = info["serial"];
        if (info.has_key("name")) product = info["name"];
    } catch (const std::exception&) {
    }
    try {
        auto mboard = usrp->get_mboard_name(0);
        if (!mboard.empty()) product = mboard;
    } catch (const std::exception&) {
    }

    // CPU format stays sc16 so the wire/protocol to the server is unchanged;
    // only the USB over-the-wire format is sc16/sc12/sc8.
    uhd::stream_args_t stream_args("sc16", opt.otw_format);
    stream_args.channels = {0};
    auto rx_stream = usrp->get_rx_stream(stream_args);

    socket_t ctrl_listener = kInvalidSocket;
    socket_t data_listener = kInvalidSocket;
    uint16_t ctrl_port = static_cast<uint16_t>(opt.ctrl_port);
    uint16_t data_port = static_cast<uint16_t>(opt.data_port);
    if (!make_listener(ctrl_listener, ctrl_port, ctrl_port) ||
        !make_listener(data_listener, data_port, data_port)) {
        close_socket(ctrl_listener);
        close_socket(data_listener);
        std::cerr << "[uhd-bridge] cannot create local listeners\n";
        return 1;
    }
    std::cout << "READY " << ctrl_port << ' ' << data_port << std::endl;

    // Android attaches one fixed control/data port pair to a helper process
    // that is started before the server core.  In that mode keep the UHD
    // session and listeners alive across client reconnects (and while waiting
    // for the server to start) instead of exiting after the first client.
    const bool persist = opt.ctrl_port > 0 && opt.data_port > 0;

    // Keep the recv buffer well below UHD's internal USB ring (64 frames by
    // default).  A 16 ms buffer at 50 MS/s is 800k samples, larger than the
    // ring, so recv(...) waits for more data than can be queued and reports
    // periodic overflows.  ~5 ms (262144 samples) drains smoothly.
    auto bridge_buff_samples = [](double rate) -> size_t {
        return static_cast<size_t>(std::min(262144.0, std::max(1024.0, rate * 0.016)));
    };
    std::string safe_product = product;
    std::replace(safe_product.begin(), safe_product.end(), ' ', '_');

    bool stream_fatal = false;
    for (;;) {
        socket_t ctrl = kInvalidSocket;
        if (persist) {
            while (ctrl == kInvalidSocket) {
                ctrl = accept_with_timeout(ctrl_listener, 1000);
            }
        } else {
            ctrl = accept_with_timeout(ctrl_listener, 30000);
        }
        socket_t data = kInvalidSocket;
        if (ctrl != kInvalidSocket) {
            data = accept_with_timeout(data_listener, persist ? 5000 : 30000);
        }
        if (!persist) {
            close_socket(ctrl_listener);
            ctrl_listener = kInvalidSocket;
            close_socket(data_listener);
            data_listener = kInvalidSocket;
        }
        if (ctrl == kInvalidSocket || data == kInvalidSocket) {
            close_socket(ctrl);
            close_socket(data);
            std::cerr << "[uhd-bridge] core did not connect to the bridge\n";
            if (persist) continue;
            return 2;
        }

        double cur_rate = actual_rate;
        double cur_freq = actual_freq;
        double cur_gain = actual_gain;
        double cur_bandwidth = bandwidth_hz;
        std::string cur_antenna = actual_antenna;
        try {
            cur_rate = usrp->get_rx_rate();
            cur_freq = usrp->get_rx_freq();
            cur_gain = usrp->get_rx_gain();
            cur_bandwidth = usrp->get_rx_bandwidth();
            cur_antenna = usrp->get_rx_antenna();
        } catch (const std::exception&) {
        }
        // antenna/product can contain spaces in exotic setups; sanitize spaces
        // so the line-based hello/state format stays parseable.
        std::replace(cur_antenna.begin(), cur_antenna.end(), ' ', '_');
        std::string hello = "OK connected rate=" + format_double(cur_rate, 3) +
            " freq=" + format_double(cur_freq, 3) +
            " gain=" + format_double(cur_gain, 3) +
            " bandwidth=" + format_double(cur_bandwidth, 3) +
            " antenna=" + cur_antenna +
            " otw=" + opt.otw_format +
            " clock=" + (opt.clock_source.empty() ? std::string("internal") : opt.clock_source) +
            " time=" + (opt.time_source.empty() ? std::string("internal") : opt.time_source) +
            " serial=" + serial +
            " product=" + safe_product;
        if (!send_line(ctrl, hello)) {
            close_socket(data);
            close_socket(ctrl);
            if (persist) continue;
            return 1;
        }

        uhd::stream_cmd_t stream_cmd(uhd::stream_cmd_t::STREAM_MODE_START_CONTINUOUS);
        stream_cmd.stream_now = true;
        try {
            rx_stream->issue_stream_cmd(stream_cmd);
        } catch (const std::exception& e) {
            std::cerr << "[uhd-bridge] start stream failed: " << e.what() << '\n';
            close_socket(data);
            close_socket(ctrl);
            stream_fatal = true;
            if (persist) break;
            return 1;
        }

        size_t buff_samples = bridge_buff_samples(cur_rate);
        std::vector<std::complex<int16_t>> buff(buff_samples);
        std::string ctrl_buf;
        uint32_t seq = 0;
        bool quit = false;
        bool session_fatal = false;

        auto handle_command = [&](const std::string& line) {
            std::istringstream is(line);
            std::string cmd;
            is >> cmd;
            for (auto& c : cmd) c = static_cast<char>(std::toupper(static_cast<unsigned char>(c)));
            try {
                if (cmd.empty()) return;
                if (cmd == "PING") {
                    send_line(ctrl, "OK pong");
                } else if (cmd == "STATE") {
                    send_line(ctrl, "OK rate=" + format_double(usrp->get_rx_rate()) +
                        " freq=" + format_double(usrp->get_rx_freq()) +
                        " gain=" + format_double(usrp->get_rx_gain()) +
                        " bandwidth=" + format_double(usrp->get_rx_bandwidth()) +
                        " antenna=" + usrp->get_rx_antenna());
                } else if (cmd == "TUNE") {
                    std::string value;
                    is >> value;
                    double freq = parse_double(value);
                    usrp->set_rx_freq(uhd::tune_request_t(freq));
                    send_line(ctrl, "OK " + format_double(usrp->get_rx_freq()));
                } else if (cmd == "RATE") {
                    std::string value;
                    is >> value;
                    double rate = parse_double(value);
                    usrp->set_rx_rate(rate);
                    double got = usrp->get_rx_rate();
                    if (bandwidth_auto) {
                        apply_bandwidth(true, 0.0);
                    } else {
                        apply_bandwidth(false, bandwidth_hz);
                    }
                    buff_samples = bridge_buff_samples(got);
                    if (buff.size() != buff_samples) buff.resize(buff_samples);
                    send_line(ctrl, "OK " + format_double(got) +
                        " bandwidth=" + format_double(bandwidth_hz));
                } else if (cmd == "BANDWIDTH") {
                    std::string value;
                    is >> value;
                    std::string low = value;
                    for (auto& c : low) c = static_cast<char>(std::tolower(static_cast<unsigned char>(c)));
                    if (low.empty() || low == "auto" || low == "0") {
                        apply_bandwidth(true, 0.0);
                    } else {
                        double hz = parse_double(value);
                        apply_bandwidth(false, hz);
                    }
                    send_line(ctrl, "OK " + format_double(bandwidth_hz));
                } else if (cmd == "GAIN") {
                    std::string value;
                    is >> value;
                    double gain = parse_double(value);
                    usrp->set_rx_gain(gain);
                    send_line(ctrl, "OK " + format_double(usrp->get_rx_gain()));
                } else if (cmd == "ANTENNA") {
                    std::string value;
                    std::getline(is, value);
                    size_t first = value.find_first_not_of(" \t\r\n");
                    if (first == std::string::npos) throw std::runtime_error("missing antenna");
                    value = value.substr(first);
                    while (!value.empty() && (value.back() == ' ' || value.back() == '\t' || value.back() == '\r' || value.back() == '\n'))
                        value.pop_back();
                    usrp->set_rx_antenna(value);
                    send_line(ctrl, "OK " + usrp->get_rx_antenna());
                } else if (cmd == "QUIT") {
                    send_line(ctrl, "OK bye");
                    quit = true;
                } else {
                    send_line(ctrl, "ERR unknown command " + cmd);
                }
            } catch (const std::exception& e) {
                send_line(ctrl, std::string("ERR ") + e.what());
            }
        };

        while (!quit) {
            while (socket_readable(ctrl)) {
                char chunk[512];
                int n = ::recv(ctrl, chunk, sizeof(chunk), 0);
                if (n <= 0) {
                    quit = true;
                    break;
                }
                ctrl_buf.append(chunk, static_cast<size_t>(n));
                size_t pos;
                while ((pos = ctrl_buf.find('\n')) != std::string::npos) {
                    std::string line = ctrl_buf.substr(0, pos);
                    ctrl_buf.erase(0, pos + 1);
                    if (!line.empty() && line.back() == '\r') line.pop_back();
                    handle_command(line);
                    if (quit) break;
                }
                if (quit) break;
            }
            if (quit) break;

            uhd::rx_metadata_t md;
            size_t n = 0;
            try {
                n = rx_stream->recv(buff.data(), buff.size(), md, 0.05, false);
            } catch (const std::exception& e) {
                std::cerr << "[uhd-bridge] recv failed: " << e.what() << '\n';
                unsigned char header[16] = {'U', 'H', 'D', 'B'};
                write_u32_le(header + 4, 0);
                write_u32_le(header + 8, 2);
                write_u32_le(header + 12, seq++);
                send_all(data, header, sizeof(header));
                session_fatal = true;
                break;
            }
            uint32_t flags = 0;
            if (md.error_code == uhd::rx_metadata_t::ERROR_CODE_OVERFLOW) {
                flags |= 1;
            } else if (md.error_code != uhd::rx_metadata_t::ERROR_CODE_NONE &&
                       md.error_code != uhd::rx_metadata_t::ERROR_CODE_TIMEOUT) {
                flags |= 2;
            }
            if (n > 0 || flags != 0) {
                unsigned char header[16] = {'U', 'H', 'D', 'B'};
                write_u32_le(header + 4, static_cast<uint32_t>(n));
                write_u32_le(header + 8, flags);
                write_u32_le(header + 12, seq++);
                if (!send_all(data, header, sizeof(header)) ||
                    (n > 0 && !send_all(data, buff.data(), n * 4))) {
                    break;
                }
            }
            if (flags & 2) {
                session_fatal = true;
                break;
            }
        }

        try {
            uhd::stream_cmd_t stop_cmd(uhd::stream_cmd_t::STREAM_MODE_STOP_CONTINUOUS);
            stop_cmd.stream_now = true;
            rx_stream->issue_stream_cmd(stop_cmd);
        } catch (const std::exception&) {
        }
        close_socket(data);
        close_socket(ctrl);
        if (!persist) break;
        if (session_fatal) {
            stream_fatal = true;
            break;
        }
    }
    close_socket(ctrl_listener);
    close_socket(data_listener);
    return stream_fatal ? 1 : 0;
}

} // namespace

#ifndef SDRSCAN_UHD_LIBRARY
int main(int argc, char** argv) {
#ifdef _WIN32
    WSADATA wsa{};
    WSAStartup(MAKEWORD(2, 2), &wsa);
#endif
    try {
        configure_images_dir();
        Options opt = parse_options(argc, argv);
        if (opt.list) return run_list(opt);
        return run_bridge(opt);
    } catch (const std::exception& e) {
        std::cerr << "[uhd-bridge] " << e.what() << '\n';
        return 1;
    }
}
#endif

#ifdef SDRSCAN_UHD_LIBRARY
// ---------------------------------------------------------------------------
// In-process shared-library API for the Rust server (like SDR++'s usrp_source
// module): no bridge process, no loopback TCP, recv writes directly into the
// caller's buffer.  Exported with a plain C ABI and loaded via libloading.
// ---------------------------------------------------------------------------
#ifdef _WIN32
#define SDRSCAN_UHD_API __declspec(dllexport)
#else
#define SDRSCAN_UHD_API __attribute__((visibility("default")))
#endif

namespace {

struct UhdLibSession {
    Options opt;
    uhd::usrp::multi_usrp::sptr usrp;
    uhd::rx_streamer::sptr rx_stream;
    bool bandwidth_auto = true;
    std::atomic<bool> fatal{false};
    double bandwidth_hz = 0.0;
    double actual_rate = 0.0;
    double actual_freq = 0.0;
    double actual_gain = 0.0;
    std::string actual_antenna;
    std::string serial;
    std::string product;
    std::chrono::steady_clock::time_point last_sample =
        std::chrono::steady_clock::now();
    std::chrono::steady_clock::time_point opened_at =
        std::chrono::steady_clock::now();
    std::mutex mtx;

    void apply_bandwidth(bool auto_mode, double requested) {
        double target = auto_mode ? usrp->get_rx_rate() : requested;
        usrp->set_rx_bandwidth(target);
        bandwidth_hz = usrp->get_rx_bandwidth();
        bandwidth_auto = auto_mode;
    }
};

void lib_set_err(char* err, int err_len, const std::string& msg) {
    if (!err || err_len <= 0) return;
    std::strncpy(err, msg.c_str(), static_cast<size_t>(err_len - 1));
    err[err_len - 1] = '\0';
}

std::string lib_reply(const std::string& text) {
    return text;
}

std::string lib_hello(const UhdLibSession& s) {
    std::string antenna = s.actual_antenna;
    std::replace(antenna.begin(), antenna.end(), ' ', '_');
    std::string product = s.product;
    std::replace(product.begin(), product.end(), ' ', '_');
    return std::string("connected") +
        " rate=" + format_double(s.actual_rate, 3) +
        " freq=" + format_double(s.actual_freq, 3) +
        " gain=" + format_double(s.actual_gain, 3) +
        " bandwidth=" + format_double(s.bandwidth_hz, 3) +
        " antenna=" + antenna +
        " otw=" + s.opt.otw_format +
        " clock=" + (s.opt.clock_source.empty() ? std::string("internal") : s.opt.clock_source) +
        " time=" + (s.opt.time_source.empty() ? std::string("internal") : s.opt.time_source) +
        " serial=" + s.serial +
        " product=" + product;
}

std::string lib_trim(const std::string& in) {
    size_t a = in.find_first_not_of(" \t\r\n");
    if (a == std::string::npos) return std::string();
    size_t b = in.find_last_not_of(" \t\r\n");
    return in.substr(a, b - a + 1);
}

// Sessions whose USB device disappeared are deliberately leaked instead of
// being destroyed: libuhd's destructors / pending WinUSB transfers can
// fail-fast the whole server process when the device is already gone
// (STATUS_STACK_BUFFER_OVERRUN), whereas a leaked session keeps the core
// alive and lets a fresh session open the receiver after it is replugged.
std::mutex g_abandoned_mutex;
std::vector<UhdLibSession*> g_abandoned;

void abandon_session(UhdLibSession* s) {
    if (!s) return;
    {
        std::lock_guard<std::mutex> lk(g_abandoned_mutex);
        g_abandoned.push_back(s);
    }
    std::cerr << "[uhd-bridge] session abandoned after device loss; "
                 "keeping core alive and waiting for reconnect\n";
}

bool looks_like_transport_error(const std::string& msg) {
    std::string low = msg;
    for (auto& c : low) c = static_cast<char>(std::tolower(static_cast<unsigned char>(c)));
    static const char* needles[] = {
        "usb", "libusb", "no_device", "no device", "disconnect",
        "ioerror", "input/output", "broken pipe", "transfer", "timed out",
        "timeout", "not responding",
    };
    for (const char* n : needles) {
        if (low.find(n) != std::string::npos) return true;
    }
    return false;
}

long long sim_fault_after_ms() {
    static const long long ms = [] {
        const char* v = std::getenv("SDRSCAN_UHD_SIMULATE_FAULT_MS");
        if (!v || !*v) return 0LL;
        try { return std::stoll(v); } catch (...) { return 0LL; }
    }();
    return ms > 0 ? ms : 0;
}

} // namespace

extern "C" {

SDRSCAN_UHD_API void* sdrscan_uhd_open(
    const char* serial,
    const char* args,
    double rate,
    double freq,
    double gain,
    const char* antenna,
    double bandwidth,
    char* err,
    int err_len) {
    std::unique_ptr<UhdLibSession> session;
    try {
        configure_images_dir();
#ifdef _WIN32
        winusb_raw_io::install();
#endif
        std::vector<std::string> owned;
        owned.push_back("sdrscan-uhd");
        owned.push_back("--rate");
        owned.push_back(format_double(rate, 3));
        owned.push_back("--freq");
        owned.push_back(format_double(freq, 3));
        owned.push_back("--gain");
        owned.push_back(format_double(gain, 3));
        if (serial && *serial) {
            owned.push_back("--serial");
            owned.push_back(serial);
        }
        if (antenna && *antenna) {
            owned.push_back("--antenna");
            owned.push_back(antenna);
        }
        if (bandwidth > 0.0) {
            owned.push_back("--bandwidth");
            owned.push_back(format_double(bandwidth, 3));
        }
        if (args && *args) {
            owned.push_back("--args");
            owned.push_back(args);
        }
        std::vector<char*> argv;
        argv.reserve(owned.size());
        for (auto& s : owned) argv.push_back(const_cast<char*>(s.c_str()));
        Options opt = parse_options(static_cast<int>(argv.size()), argv.data());

        session = std::make_unique<UhdLibSession>();
        session->opt = opt;
        uhd::device_addr_t addr(make_device_args(opt));
        session->usrp = uhd::usrp::multi_usrp::make(addr);
        auto& usrp = session->usrp;

        if (!opt.clock_source.empty()) usrp->set_clock_source(opt.clock_source);
        if (!opt.time_source.empty()) usrp->set_time_source(opt.time_source);

        usrp->set_rx_rate(opt.rate);
        session->actual_rate = usrp->get_rx_rate();
        usrp->set_rx_freq(uhd::tune_request_t(opt.freq));
        session->actual_freq = usrp->get_rx_freq();
        usrp->set_rx_gain(opt.gain);
        session->actual_gain = usrp->get_rx_gain();
        if (!opt.antenna.empty()) usrp->set_rx_antenna(opt.antenna);
        session->actual_antenna = usrp->get_rx_antenna();

        try {
            if (opt.bandwidth > 0.0) {
                session->apply_bandwidth(false, opt.bandwidth);
            } else {
                session->apply_bandwidth(true, 0.0);
            }
        } catch (const std::exception& e) {
            session->bandwidth_auto = true;
            try {
                session->bandwidth_hz = usrp->get_rx_bandwidth();
            } catch (const std::exception&) {
                session->bandwidth_hz = 0.0;
            }
            std::cerr << "[uhd-bridge] bandwidth not applied: " << e.what() << '\n';
        }

        session->serial = opt.serial;
        session->product = "B200mini";
        try {
            auto info = usrp->get_usrp_rx_info(0);
            if (info.has_key("serial") && session->serial.empty()) session->serial = info["serial"];
            if (info.has_key("name")) session->product = info["name"];
        } catch (const std::exception&) {
        }
        try {
            auto mboard = usrp->get_mboard_name(0);
            if (!mboard.empty()) session->product = mboard;
        } catch (const std::exception&) {
        }

        uhd::stream_args_t stream_args("sc16", opt.otw_format);
        stream_args.channels = {0};
        session->rx_stream = usrp->get_rx_stream(stream_args);
        uhd::stream_cmd_t stream_cmd(uhd::stream_cmd_t::STREAM_MODE_START_CONTINUOUS);
        stream_cmd.stream_now = true;
        session->rx_stream->issue_stream_cmd(stream_cmd);
        session->opened_at = std::chrono::steady_clock::now();
        session->last_sample = session->opened_at;
        return static_cast<void*>(session.release());
    } catch (const std::exception& e) {
        if (session && (session->usrp || session->rx_stream)) {
            // Device vanished mid-open after UHD objects were created; never
            // run their destructors on a dead USB handle.
            abandon_session(session.release());
        }
        lib_set_err(err, err_len, e.what());
        return nullptr;
    } catch (...) {
        if (session && (session->usrp || session->rx_stream)) {
            abandon_session(session.release());
        }
        lib_set_err(err, err_len, "unknown UHD open error");
        return nullptr;
    }
}

SDRSCAN_UHD_API int sdrscan_uhd_control(
    void* handle, const char* line, char* reply, int reply_len) {
    if (!handle || !line) return -1;
    auto* s = static_cast<UhdLibSession*>(handle);
    std::lock_guard<std::mutex> lock(s->mtx);
    if (s->fatal) {
        lib_set_err(reply, reply_len, "USRP device disconnected");
        return -1;
    }
    try {
        std::istringstream is(line);
        std::string cmd;
        is >> cmd;
        for (auto& c : cmd) c = static_cast<char>(std::toupper(static_cast<unsigned char>(c)));
        std::string rest;
        std::getline(is, rest);
        rest = lib_trim(rest);
        std::string out;
        if (cmd == "PING") {
            out = "pong";
        } else if (cmd == "STATE") {
            out = "rate=" + format_double(s->usrp->get_rx_rate(), 3) +
                " freq=" + format_double(s->usrp->get_rx_freq(), 3) +
                " gain=" + format_double(s->usrp->get_rx_gain(), 3) +
                " bandwidth=" + format_double(s->usrp->get_rx_bandwidth(), 3) +
                " antenna=" + s->usrp->get_rx_antenna();
        } else if (cmd == "HELLO") {
            out = lib_hello(*s);
        } else if (cmd == "TUNE") {
            double f = parse_double(rest);
            s->usrp->set_rx_freq(uhd::tune_request_t(f));
            s->actual_freq = s->usrp->get_rx_freq();
            out = format_double(s->actual_freq, 3);
        } else if (cmd == "RATE") {
            double r = parse_double(rest);
            s->usrp->set_rx_rate(r);
            s->actual_rate = s->usrp->get_rx_rate();
            if (s->bandwidth_auto) {
                s->apply_bandwidth(true, 0.0);
            } else {
                s->apply_bandwidth(false, s->bandwidth_hz);
            }
            out = format_double(s->actual_rate, 3) + " bandwidth=" + format_double(s->bandwidth_hz, 3);
        } else if (cmd == "BANDWIDTH") {
            std::string low = rest;
            for (auto& c : low) c = static_cast<char>(std::tolower(static_cast<unsigned char>(c)));
            if (low.empty() || low == "auto" || low == "0") {
                s->apply_bandwidth(true, 0.0);
            } else {
                s->apply_bandwidth(false, parse_double(rest));
            }
            out = format_double(s->bandwidth_hz, 3);
        } else if (cmd == "GAIN") {
            double g = parse_double(rest);
            s->usrp->set_rx_gain(g);
            s->actual_gain = s->usrp->get_rx_gain();
            out = format_double(s->actual_gain, 3);
        } else if (cmd == "ANTENNA") {
            if (rest.empty()) throw std::runtime_error("missing antenna");
            s->usrp->set_rx_antenna(rest);
            s->actual_antenna = s->usrp->get_rx_antenna();
            std::string token = s->actual_antenna;
            std::replace(token.begin(), token.end(), ' ', '_');
            out = token;
        } else {
            if (reply && reply_len > 0) lib_set_err(reply, reply_len, "unknown command " + cmd);
            return -1;
        }
        if (reply && reply_len > 0) {
            std::strncpy(reply, out.c_str(), static_cast<size_t>(reply_len - 1));
            reply[reply_len - 1] = '\0';
        }
        return 0;
    } catch (const std::exception& e) {
        const std::string msg = e.what();
        if (looks_like_transport_error(msg)) s->fatal = true;
        lib_set_err(reply, reply_len, msg);
        return -1;
    } catch (...) {
        s->fatal = true;
        lib_set_err(reply, reply_len, "unknown UHD control error");
        return -1;
    }
}

SDRSCAN_UHD_API long sdrscan_uhd_recv(
    void* handle,
    void* out_sc16,
    size_t max_samples,
    unsigned int* flags_out,
    int timeout_ms) {
    if (flags_out) *flags_out = 0;
    if (!handle || !out_sc16) return -1;
    auto* s = static_cast<UhdLibSession*>(handle);
    std::lock_guard<std::mutex> lock(s->mtx);
    if (s->fatal) {
        if (flags_out) *flags_out = 2;
        return -1;
    }
    try {
        const auto sim_ms = sim_fault_after_ms();
        if (sim_ms > 0
            && std::chrono::duration_cast<std::chrono::milliseconds>(
                   std::chrono::steady_clock::now() - s->opened_at)
                   .count()
                >= sim_ms) {
            s->fatal = true;
            if (flags_out) *flags_out = 2;
            return -1;
        }
        uhd::rx_metadata_t md;
        double timeout = timeout_ms > 0 ? static_cast<double>(timeout_ms) / 1000.0 : 0.0;
        size_t n = s->rx_stream->recv(
            reinterpret_cast<std::complex<int16_t>*>(out_sc16), max_samples, md, timeout, false);
        unsigned int flags = 0;
        if (md.error_code == uhd::rx_metadata_t::ERROR_CODE_OVERFLOW) {
            flags |= 1;
        } else if (md.error_code != uhd::rx_metadata_t::ERROR_CODE_NONE &&
                   md.error_code != uhd::rx_metadata_t::ERROR_CODE_TIMEOUT) {
            flags |= 2;
        }
        if (n > 0) {
            s->last_sample = std::chrono::steady_clock::now();
        } else if (flags == 0
                   && std::chrono::steady_clock::now() - s->last_sample
                          > std::chrono::milliseconds(2000)) {
            // libuhd's USB task loop can die silently after an unplug and
            // recv() then only returns TIMEOUT forever.  Treat a long
            // no-sample stall as device loss so the core retries/reconnects.
            flags |= 2;
        }
        if (flags & 2) s->fatal = true;
        if (flags_out) *flags_out = flags;
        if (flags & 2) return -1;
        return static_cast<long>(n);
    } catch (...) {
        s->fatal = true;
        if (flags_out) *flags_out = 2;
        return -1;
    }
}

SDRSCAN_UHD_API void sdrscan_uhd_abandon(void* handle) {
    if (!handle) return;
    auto* s = static_cast<UhdLibSession*>(handle);
    // Lock-free: the receiver thread may be blocked inside a UHD call holding
    // s->mtx when USB disappears; abandoning must still be possible.
    s->fatal.store(true, std::memory_order_release);
}

SDRSCAN_UHD_API void sdrscan_uhd_close(void* handle) {
    if (!handle) return;
    auto* s = static_cast<UhdLibSession*>(handle);
    bool fatal = false;
    {
        std::lock_guard<std::mutex> lock(s->mtx);
        fatal = s->fatal;
        if (!fatal) {
            try {
                uhd::stream_cmd_t stop_cmd(uhd::stream_cmd_t::STREAM_MODE_STOP_CONTINUOUS);
                stop_cmd.stream_now = true;
                if (s->rx_stream) s->rx_stream->issue_stream_cmd(stop_cmd);
            } catch (const std::exception& e) {
                if (looks_like_transport_error(e.what())) {
                    s->fatal = true;
                    fatal = true;
                }
            } catch (...) {
                s->fatal = true;
                fatal = true;
            }
        }
    }
    if (fatal) {
        abandon_session(s);
        return;
    }
    delete s;
}

SDRSCAN_UHD_API int sdrscan_uhd_list(char* out, int out_len) {
    if (!out || out_len <= 0) return -1;
    out[0] = '\0';
    try {
        configure_images_dir();
        uhd::device_addr_t hint("type=b200");
        auto addrs = uhd::device::find(hint, uhd::device::USRP);
        std::string text;
        for (const auto& addr : addrs) {
            std::string serial = addr.get("serial", "");
            std::string product = addr.get("product", "");
            std::string name = addr.get("name", "");
            if (product.empty()) product = name.empty() ? "USRP" : name;
            if (name.empty()) name = product;
            text += serial + "\t" + product + "\t" + name + "\n";
        }
        std::strncpy(out, text.c_str(), static_cast<size_t>(out_len - 1));
        out[out_len - 1] = '\0';
        return 0;
    } catch (...) {
        return -1;
    }
}

} // extern "C"
#endif // SDRSCAN_UHD_LIBRARY

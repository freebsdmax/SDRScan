DSD-FME (Windows x86-64 Cygwin portable build, 20260715)
=========================================================

Upstream: https://github.com/lwvmobile/dsd-fme
Release asset: dsd-fme-x86-64-cygwin-portable-20260715.zip

This directory contains the files needed to run dsd-fme.exe without the
rest of the portable shell (bash, mintty, X11 tools, docs):
  dsd-fme.exe, cygwin1.dll and the 25 Cygwin runtime DLLs it depends on.
The server starts it as a child process (see server/core/app/decoder.py)
with stdin/stdout pipes; no PulseAudio, terminal or network audio is used.

License: DSD-FME is ISC-licensed; mbelib (AMBE/IMBE codec) ships with its
own permissive license and patent notice. See the upstream repositories:
  https://github.com/lwvmobile/dsd-fme
  https://github.com/szechyjs/mbelib

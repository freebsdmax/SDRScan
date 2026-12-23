# SPDX-License-Identifier: GPL-3.0-or-later
from pathlib import Path

path = Path(r"D:\sdrscan\server\windows-gui\SdrScan.ServerGui\MainWindow.xaml")
lines = path.read_text(encoding="utf-8").splitlines()

start = next(i for i, line in enumerate(lines) if line.strip() == '<TabItem Header="  Налаштування  ">')
end_control = next(i for i, line in enumerate(lines) if line.strip() == "</TabControl>")
end_tab = max(i for i in range(start, end_control) if lines[i].strip() == "</TabItem>")

block = '''            <TabItem Header="  Налаштування  ">
                <ScrollViewer VerticalScrollBarVisibility="Auto" HorizontalScrollBarVisibility="Disabled"
                              Margin="12">
                    <StackPanel MaxWidth="1000" HorizontalAlignment="Center">

                        <TextBlock Text="Налаштування сервера" FontSize="20" FontWeight="SemiBold"/>
                        <TextBlock Text="Зміни застосовуються після збереження та перезапуску сервера."
                                   Foreground="{StaticResource Muted}" FontSize="12" Margin="0,4,0,0"/>

                        <Grid Margin="0,16,0,0">
                            <Grid.ColumnDefinitions>
                                <ColumnDefinition Width="*"/>
                                <ColumnDefinition Width="14"/>
                                <ColumnDefinition Width="*"/>
                            </Grid.ColumnDefinitions>

                            <StackPanel Grid.Column="0">
                                <Border Style="{StaticResource CardBorder}" Margin="0,0,0,12">
                                    <StackPanel>
                                        <TextBlock Style="{StaticResource Section}" Text="СЕРВЕР"/>

                                        <Grid>
                                            <Grid.ColumnDefinitions>
                                                <ColumnDefinition Width="*"/>
                                                <ColumnDefinition Width="12"/>
                                                <ColumnDefinition Width="130"/>
                                            </Grid.ColumnDefinitions>
                                            <StackPanel Grid.Column="0">
                                                <TextBlock Text="Адреса" Style="{StaticResource Label}" Margin="0,0,0,5"/>
                                                <TextBox x:Name="HostBox" Text="0.0.0.0"/>
                                                <TextBlock Text="0.0.0.0 — слухати всі інтерфейси"
                                                           Foreground="{StaticResource Muted}" FontSize="10"
                                                           Margin="0,4,0,0" TextWrapping="Wrap"/>
                                            </StackPanel>
                                            <StackPanel Grid.Column="2">
                                                <TextBlock Text="Порт" Style="{StaticResource Label}" Margin="0,0,0,5"/>
                                                <TextBox x:Name="PortBox" Text="47391"/>
                                                <TextBlock Text="типово 47391"
                                                           Foreground="{StaticResource Muted}" FontSize="10"
                                                           Margin="0,4,0,0"/>
                                            </StackPanel>
                                        </Grid>

                                        <Border Height="1" Background="{StaticResource Line}" Margin="0,14,0,12"/>

                                        <CheckBox x:Name="MockCheck"
                                                  Content="Режим емулятора (mock) — без донгла"
                                                  Checked="ModeChanged" Unchecked="ModeChanged"/>
                                        <TextBlock Text="Увімкніть, щоб перевірити зв'язок із клієнтом без SDR."
                                                   Foreground="{StaticResource Muted}" FontSize="10"
                                                   Margin="0,5,0,0" TextWrapping="Wrap"/>
                                    </StackPanel>
                                </Border>

                                <Border Style="{StaticResource CardBorder}">
                                    <StackPanel>
                                        <TextBlock Style="{StaticResource Section}" Text="RTL-SDR / RTL_TCP"/>

                                        <Grid>
                                            <Grid.ColumnDefinitions>
                                                <ColumnDefinition Width="*"/>
                                                <ColumnDefinition Width="12"/>
                                                <ColumnDefinition Width="130"/>
                                            </Grid.ColumnDefinitions>
                                            <StackPanel Grid.Column="0">
                                                <TextBlock Text="Хост" Style="{StaticResource Label}" Margin="0,0,0,5"/>
                                                <TextBox x:Name="RtlHostBox" Text="127.0.0.1"/>
                                            </StackPanel>
                                            <StackPanel Grid.Column="2">
                                                <TextBlock Text="Порт" Style="{StaticResource Label}" Margin="0,0,0,5"/>
                                                <TextBox x:Name="RtlPortBox" Text="1234"/>
                                            </StackPanel>
                                        </Grid>

                                        <CheckBox x:Name="AutoRtlCheck" Margin="0,12,0,0"
                                                  Content="Запускати rtl_tcp автоматично"
                                                  Checked="ModeChanged" Unchecked="ModeChanged"/>
                                        <TextBlock Text="Донгл підключений до цього ПК; потрібен драйвер WinUSB (Zadig)."
                                                   Foreground="{StaticResource Muted}" FontSize="10"
                                                   Margin="0,5,0,0" TextWrapping="Wrap"/>
                                    </StackPanel>
                                </Border>
                            </StackPanel>

                            <StackPanel Grid.Column="2">
                                <Border Style="{StaticResource CardBorder}" Margin="0,0,0,12">
                                    <StackPanel>
                                        <TextBlock Style="{StaticResource Section}" Text="ЗБЕРІГАННЯ"/>

                                        <Grid>
                                            <Grid.ColumnDefinitions>
                                                <ColumnDefinition Width="*"/>
                                                <ColumnDefinition Width="12"/>
                                                <ColumnDefinition Width="*"/>
                                            </Grid.ColumnDefinitions>
                                            <StackPanel Grid.Column="0">
                                                <TextBlock Text="Зберігати записи, год"
                                                           Style="{StaticResource Label}" Margin="0,0,0,5"/>
                                                <TextBox x:Name="RetentionBox" Text="72"/>
                                            </StackPanel>
                                            <StackPanel Grid.Column="2">
                                                <TextBlock Text="Макс. запис, с"
                                                           Style="{StaticResource Label}" Margin="0,0,0,5"/>
                                                <TextBox x:Name="MaxRecordBox" Text="300"/>
                                            </StackPanel>
                                        </Grid>

                                        <TextBlock Text="Тека даних (порожньо = за замовчуванням)"
                                                   Style="{StaticResource Label}" Margin="0,12,0,5"/>
                                        <Grid>
                                            <Grid.ColumnDefinitions>
                                                <ColumnDefinition Width="*"/>
                                                <ColumnDefinition Width="8"/>
                                                <ColumnDefinition Width="Auto"/>
                                            </Grid.ColumnDefinitions>
                                            <TextBox x:Name="DataDirBox" Grid.Column="0"/>
                                            <Button Grid.Column="2" Content="Огляд…" Click="BrowseDataDir_Click"/>
                                        </Grid>
                                        <TextBlock Text="База, записи та профіль зберігаються в цій теці."
                                                   Foreground="{StaticResource Muted}" FontSize="10"
                                                   Margin="0,5,0,0" TextWrapping="Wrap"/>
                                    </StackPanel>
                                </Border>

                                <Border Style="{StaticResource CardBorder}">
                                    <StackPanel>
                                        <TextBlock Style="{StaticResource Section}" Text="АВТОЗАПУСК"/>
                                        <CheckBox x:Name="AutoStartCheck"
                                                  Content="Запускати сервер при відкритті вікна"/>
                                        <TextBlock Text="Корисно, якщо вікно відкривається вручну."
                                                   Foreground="{StaticResource Muted}" FontSize="10"
                                                   Margin="0,5,0,0" TextWrapping="Wrap"/>
                                        <CheckBox x:Name="StartWithWindowsCheck" Margin="0,10,0,0"
                                                  Content="Запускати сервер при старті Windows"
                                                  Checked="StartWithWindowsChanged"
                                                  Unchecked="StartWithWindowsChanged"/>
                                        <TextBlock Text="Додає запис до автозапуску поточного користувача."
                                                   Foreground="{StaticResource Muted}" FontSize="10"
                                                   Margin="0,5,0,0" TextWrapping="Wrap"/>
                                    </StackPanel>
                                </Border>
                            </StackPanel>
                        </Grid>

                        <StackPanel Orientation="Horizontal" Margin="0,16,0,16">
                            <Button Content="Зберегти налаштування" Click="SaveConfig_Click"
                                    Background="#2AA76B" BorderBrush="#2AA76B" Foreground="#04110A"
                                    FontWeight="SemiBold" Padding="16,8"/>
                            <Button Content="📂 Конфіг" Click="OpenConfigFolder_Click" Margin="8,0,0,0"/>
                        </StackPanel>

                    </StackPanel>
                </ScrollViewer>
            </TabItem>'''

out = lines[:start] + block.splitlines() + lines[end_tab + 1:]
path.write_text("\n".join(out) + "\n", encoding="utf-8")
print(f"settings tab replaced: lines {start + 1}..{end_tab + 1}")

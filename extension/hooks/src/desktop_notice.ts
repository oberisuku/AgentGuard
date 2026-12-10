import { execFile } from 'node:child_process';
import { join } from 'node:path';

// This constant script receives all runtime text and URLs as data through the environment.
const WINDOWS_DIALOG = `
$ErrorActionPreference = 'Stop'
$ProgressPreference = 'SilentlyContinue'
$openConsole = $false
try {
  Add-Type -AssemblyName PresentationFramework
  [xml]$layout = @'
<Window xmlns="http://schemas.microsoft.com/winfx/2006/xaml/presentation"
        xmlns:x="http://schemas.microsoft.com/winfx/2006/xaml"
        Width="520" SizeToContent="Height" ResizeMode="NoResize"
        WindowStartupLocation="CenterScreen" Topmost="True" ShowActivated="True"
        Background="#F4F7FB" FontFamily="Microsoft YaHei UI, Segoe UI"
        UseLayoutRounding="True" SnapsToDevicePixels="True">
  <Window.Resources>
    <Style TargetType="Button">
      <Setter Property="Padding" Value="16,8"/>
      <Setter Property="MinHeight" Value="38"/>
      <Setter Property="FontSize" Value="13"/>
      <Setter Property="Cursor" Value="Hand"/>
      <Setter Property="Template">
        <Setter.Value>
          <ControlTemplate TargetType="Button">
            <Border x:Name="Surface" CornerRadius="6" BorderThickness="1"
                    BorderBrush="{TemplateBinding BorderBrush}"
                    Background="{TemplateBinding Background}"
                    Padding="{TemplateBinding Padding}">
              <ContentPresenter HorizontalAlignment="Center" VerticalAlignment="Center"/>
            </Border>
            <ControlTemplate.Triggers>
              <Trigger Property="IsMouseOver" Value="True">
                <Setter TargetName="Surface" Property="Opacity" Value="0.85"/>
              </Trigger>
              <Trigger Property="IsPressed" Value="True">
                <Setter TargetName="Surface" Property="Opacity" Value="0.68"/>
              </Trigger>
              <Trigger Property="IsKeyboardFocused" Value="True">
                <Setter TargetName="Surface" Property="BorderBrush" Value="#4A90E2"/>
                <Setter TargetName="Surface" Property="BorderThickness" Value="2"/>
              </Trigger>
            </ControlTemplate.Triggers>
          </ControlTemplate>
        </Setter.Value>
      </Setter>
    </Style>
  </Window.Resources>
  <StackPanel>
    <Border Background="#12253D" Padding="24,17">
      <StackPanel>
        <TextBlock Text="AgentGuard" FontSize="13" Foreground="#C2D7F4"/>
        <TextBlock x:Name="NoticeHeading" Margin="0,5,0,0" FontSize="23"
                   FontWeight="SemiBold" Foreground="White" TextWrapping="Wrap"/>
      </StackPanel>
    </Border>
    <Border Background="White" BorderBrush="#D6E0EB" BorderThickness="1"
            CornerRadius="8" Padding="15,13" Margin="24,20,24,0">
      <ScrollViewer MaxHeight="230" VerticalScrollBarVisibility="Auto"
                    HorizontalScrollBarVisibility="Disabled" Focusable="False">
        <TextBlock x:Name="NoticeBody" Foreground="#17263A" FontSize="14"
                   LineHeight="23" TextWrapping="Wrap"/>
      </ScrollViewer>
    </Border>
    <StackPanel Orientation="Horizontal" HorizontalAlignment="Right" Margin="24,18,24,22">
      <Button x:Name="Dismiss" Content="关闭" IsCancel="True" MinWidth="76" Margin="0,0,10,0"
              Foreground="#234572" BorderBrush="#A4B9D4" Background="White"/>
      <Button x:Name="OpenConsole" Content="打开 Web 控制台" FontWeight="SemiBold"
              Foreground="White" BorderBrush="#1554AD" Background="#1554AD"/>
    </StackPanel>
  </StackPanel>
</Window>
'@
  $reader = New-Object System.Xml.XmlNodeReader $layout
  try { $window = [Windows.Markup.XamlReader]::Load($reader) } finally { $reader.Close() }
  $window.Title = $env:AG_NOTICE_TITLE
  $window.FindName('NoticeHeading').Text = $env:AG_NOTICE_TITLE -replace '^AgentGuard +', ''
  $window.FindName('NoticeBody').Text = $env:AG_NOTICE_TEXT
  $window.FindName('OpenConsole').Add_Click({ $window.DialogResult = $true })
  $window.Add_ContentRendered({
    $null = $window.Activate()
    $null = $window.FindName('Dismiss').Focus()
  })
  $openConsole = $window.ShowDialog() -eq $true
} catch {
  [Console]::Error.WriteLine('WPF notice unavailable: ' + $_.Exception.Message)
  Add-Type -TypeDefinition @"
using System;
using System.Runtime.InteropServices;
public static class AgentGuardNativeDialog {
  [DllImport("user32.dll", CharSet = CharSet.Unicode, EntryPoint = "MessageBoxW")]
  public static extern int Show(IntPtr owner, string message, string title, uint flags);
}
"@
  # Yes/No, Information, default No, foreground and topmost.
  $message = $env:AG_NOTICE_TEXT + [Environment]::NewLine + [Environment]::NewLine + '是否打开 Web 控制台？'
  $answer = [AgentGuardNativeDialog]::Show([IntPtr]::Zero, $message, $env:AG_NOTICE_TITLE, 0x50144)
  if ($answer -eq 0) { throw 'MessageBoxW could not display the notice' }
  $openConsole = $answer -eq 6
}
if ($openConsole) { Start-Process -FilePath $env:AG_NOTICE_URL }
`;
const WINDOWS_DIALOG_COMMAND = Buffer.from(WINDOWS_DIALOG, 'utf16le').toString('base64');

export function showDesktopNotice(title: string, message: string, url: string,
                                  timeoutMs: number): () => void {
  const notice = `${title}\n${message}\n${url}`;
  console.info(notice);
  const link = new URL(url);
  if (process.platform !== 'win32' || !['http:', 'https:'].includes(link.protocol)
      || link.username || link.password || timeoutMs <= 0) return () => {};

  // Pass only the host environment needed by Windows/PowerShell, without Hub credentials.
  const { SystemRoot, WINDIR, PATH, TEMP, TMP, USERPROFILE, APPDATA, LOCALAPPDATA } = process.env;
  const powershell = join(SystemRoot || 'C:\\Windows', 'System32', 'WindowsPowerShell', 'v1.0', 'powershell.exe');
  const child = execFile(powershell, ['-NoProfile', '-NonInteractive', '-STA', '-EncodedCommand', WINDOWS_DIALOG_COMMAND], {
    env: { SystemRoot, WINDIR, PATH, TEMP, TMP, USERPROFILE, APPDATA, LOCALAPPDATA,
      AG_NOTICE_TITLE: title, AG_NOTICE_TEXT: message, AG_NOTICE_URL: link.href },
    windowsHide: true,
    timeout: Math.ceil(timeoutMs),
  }, (error, _stdout, stderr) => {
    if (stderr || (error && !error.killed)) {
      console.warn('[AgentGuard] 桌面提示：', stderr.trim().slice(0, 400) || error?.code);
    }
  });
  return () => { if (child.exitCode === null && !child.killed) child.kill(); };
}

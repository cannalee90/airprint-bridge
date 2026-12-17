# AirPrint Bridge for macOS

[한국어](README.ko.md) · [MIT license](LICENSE)

Share an IPP network printer with iPhone, iPad and Mac. A logged-in Mac advertises the printer over Bonjour and converts each document to PWG Raster with CoreGraphics, ImageIO and libcups. It needs no VM, vendor driver or Python packages.

**Use a trusted LAN only.** Anyone on the allowed network can print, cancel jobs and read status. Traffic is unencrypted. Never forward the port to the internet.

## Check compatibility in about 10 seconds

Download the source from **Code → Download ZIP** or clone this repository. Keep the folder in a permanent location. Open Terminal in the folder. You need macOS Command Line Tools with Python 3.9 or later and Clang with C2x support. Run `xcode-select --install` first if needed.

```sh
/usr/bin/python3 -B setup.py --discover-only
```

A numbered entry means the printer replied to an IPP query and passed the compatibility checks. The command sends no print job. If you see an AirPrint notice, try the existing printer first. The CLI and status page use Korean labels.

- Requires Bonjour `_ipp._tcp` on the same private IPv4 LAN, IPP 2.0, `image/pwg-raster`, a model and a stable printer UUID. USB-only, authenticated and IPPS-only printers are outside this release.
- Supports A4 and US Letter, square 300 or 600 dpi and 8-bit grayscale or 24-bit sRGB. The bridge uses the reported default paper when supported, the highest compatible resolution and the available sides. It prefers margins from the default media collection, then the largest reported value for each edge.
- Missing optional attributes fall back to the general printer resolution, then 300 dpi, A4, grayscale, simplex and 6.35 mm margins. Explicitly incompatible capabilities are rejected. Discovery cannot guarantee paper feed, duplex orientation or print quality.

## Three-minute setup

1. Turn on the printer. Connect the Mac to the same network by Ethernet or Wi-Fi. Stay signed in.
2. Run `/usr/bin/python3 -B setup.py`. Enter the printer number. Check the address and network shown, then type `y` to build the helpers and start sharing.
3. Allow **Python** local network access when macOS asks. Open the printed status URL and wait for the printer to come online. In the iOS or macOS print dialog, select the advertised name.

Preview step 2 with `/usr/bin/python3 -B setup.py --dry-run --printer 1`. For an unattended installation use `--non-interactive --printer 1` only after checking the current list. Numbers can change. Optional flags include `--interface` for a physical network device, `--name` for the shared name and `--port` for the single listening port.

Setup creates `~/.config/airprint-bridge/config.json` with mode 0600 and `~/Library/LaunchAgents/com.local.airprint-bridge.plist`. It refuses to replace either file. Keep the generated UUID and the job counter. To narrow access, edit `allowed_cidrs` in the local configuration and restart. See [the example](config.json.example). The service starts at login and stops at logout. Keep the Mac awake.

## How it works

```mermaid
flowchart LR
  Client[iPhone / iPad / Mac] -->|Bonjour and IPP| Bridge[Mac LaunchAgent]
  Monitor[Browser or monitor] -->|GET on same port| Bridge
  Bridge -->|one document at a time| Renderer[CoreGraphics / ImageIO / libcups]
  Renderer -->|PWG Raster| Bridge
  Bridge -->|IPP| Printer[Network printer]
```

The bridge accepts PDF, JPEG, PNG, URF and PWG Raster. It checks the printer model and UUID before processing each job. It sends the requested copy count once and never retries an uncertain submission. Identity checks do not authenticate the printer.

## Status and monitoring

Open the setup URL or use the local endpoint below. Replace the example port with the configured one.

```sh
curl -fsS http://127.0.0.1:8765/healthz
```

`GET /` shows the listener, bridge UUID, printer capabilities and ten recent jobs. No document, job title or submitting user is shown. `GET /healthz` returns JSON containing `ok`, `uptime_seconds`, `advertising`, `printer.online`, `printer.model`, `printer.address`, `jobs.active` and `jobs.retained`. Check `ok` in your monitor. HTTP 200 means the bridge answered even if the printer is offline. Both routes support HEAD and read cached state. The bridge checks the printer about every 30 seconds while idle. Reload for updates.

## Troubleshooting and limits

- **No printer found** — Check Bonjour, Wi-Fi client isolation and the active interface. Setup accepts private networks of /16 or smaller address space. If a VPN owns the default route, specify the physical device with `--interface`.
- **Setup works but status is offline** — Open System Settings → Privacy & Security → Local Network and enable Python. A LaunchAgent needs its own permission even if Terminal works. See [Apple TN3179](https://developer.apple.com/documentation/technotes/tn3179-understanding-local-network-privacy). Check the printer address and consider a DHCP reservation. The bridge also tries Bonjour by UUID.
- **Job failed** — Check the paper tray before resending. One job accepts one document of up to 30 pages. Limits include 64 MiB per HTTP request, 45 seconds to receive it, 8 active jobs, 128 MiB queued, 50 million pixels per input image or raster page and 512 MiB of converted output. Conversion runs in a separate process for up to 100 seconds. Temporary files are unlinked immediately. Restarting discards pending jobs and in-memory history.
- **Service management** — Wait for active jobs to finish. Use the following commands from the logged-in Mac user account.

```sh
service="gui/$(id -u)/com.local.airprint-bridge"
launchctl print "$service"
tail -n 10 ~/.config/airprint-bridge/{service,error}.log
# Restart after editing configuration or rebuilding with make
launchctl kickstart -k "$service"
# Stop for this login session
launchctl bootout "$service"
# Start again after stopping
launchctl bootstrap "gui/$(id -u)" ~/Library/LaunchAgents/com.local.airprint-bridge.plist
```

To uninstall, stop the service and move the plist out of LaunchAgents. Archive the local configuration separately. For development run `make check` and `make test`. Tests use a loopback printer and never print on paper.

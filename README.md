# ChatAI

A small Windows widget that adds a button to the taskbar, next to the system tray, and opens your favorite AI chat sites in a compact, always-on-top window. No API keys needed: it embeds the official websites and keeps you logged in.

<!-- Add a screenshot: put it in the repo as screenshot.png -->
<!-- ![ChatAI screenshot](screenshot.png) -->

<table>
  <tr>
    <td><img src="Preview/Image%201.png" alt="Image 1" width="400"></td>
    <td><img src="Preview/Image%202.png" alt="Image 2" width="400"></td>
  </tr>
</table>
## Features

- **Taskbar button** just left of the tray, with a transparent icon that follows the Windows light/dark theme
- **Multiple services** in one window, switchable from a dropdown in the header (or with `Ctrl+Tab`):
  ChatGPT, Claude, Gemini, Z.ai, and Arena (easy to add more)
- **Pinned to the bottom-right corner** above the taskbar and not draggable. Resize it from the left edge, top edge, or top-left corner
- **Pin button:** when off, the window hides as soon as you click outside it. When on, it stays open
- **Free memory:**
  - The **✕** button frees every loaded service and hides the window
  - The **🧹** menu frees a single service or all of them, and clears the cache
  - Optional auto-free of idle services after 5, 15, or 30 minutes
- **Persistent login:** log in once per site and the session is remembered
- **Rounded corners:** native on Windows 11, masked on Windows 10
- **Starts with Windows**, with a single-instance guard so only one copy runs
- Also adds a regular **tray icon** with the same menu

## Requirements

- Windows 10 or 11
- Python 3.9 or newer
- [PySide6](https://pypi.org/project/PySide6/), which includes the Chromium-based QtWebEngine

## Installation

```powershell
git clone https://github.com/<your-username>/chatai.git
cd chatai
pip install -r requirements.txt
```

`requirements.txt`:

```
PySide6
```

## Usage

Run without a console window:

```powershell
pythonw chatai.py
```

Or rename the file to `chatai.pyw` and double-click it. To see error messages while debugging, run `python chatai.py` instead.

On the first run, ChatAI registers itself to start with Windows. The button appears just left of the tray, and a tray icon appears too (check the `^` overflow menu).

| Action | Result |
|---|---|
| Left-click the taskbar button or tray icon | Show or hide the chat |
| Right-click the button or tray icon | Menu: Open / Hide, New chat, Reload, Free memory, Start with Windows, Quit |
| Header dropdown, or `Ctrl+Tab` | Switch service |
| 📌 | Pin: stay open when clicking outside |
| 🧹 | Free memory for one service, or all |
| ✕ (or `Alt+F4`) | Free all services and hide |
| `Esc` | Hide only (nothing is freed) |
| `F5` | Reload the current service |

### Hiding behavior

| Trigger | What happens |
|---|---|
| ✕ button | Closes login popups, frees all services, hides |
| Click outside (pin off) | Hides only, pages stay loaded |
| Click outside (pin on) | Nothing |
| `Esc`, taskbar button, tray menu | Hides only |

Freed services reload automatically the next time you open the window. Your conversations stay safe on each website. Only unsent text and scroll position are lost.

## Configuration

Everything is at the top of `chatai.py` or in the `ChatPopup` class.

**Add or remove services** by editing `SERVICES`:

```python
SERVICES = {
    "ChatGPT": "https://chatgpt.com/",
    "Claude":  "https://claude.ai/new",
    "Gemini":  "https://gemini.google.com/app",
    "Z.ai":    "https://chat.z.ai/",
    "Arena":   "https://arena.ai/",
}
```

The dropdown, the memory menu, and `Ctrl+Tab` update automatically.

| Setting | Where | Default |
|---|---|---|
| Gap from screen edge and taskbar | `ChatPopup.MARGIN` | `8` |
| Corner radius (Win10 / manual mode) | `ChatPopup.RADIUS` | `12` |
| Minimum window size | `ChatPopup.MIN_W`, `MIN_H` | `320 × 400` |
| Auto-free options | `ChatPopup.AUTO_FREE_CHOICES` | Off / 5 / 15 / 30 min |
| Taskbar button icon size | `TaskbarButton.ICON_SIZE` | `24` |
| Native Win11 rounding | `NATIVE_ROUND` | `True` on Win11 |

**Custom icon:** put an `icon.svg`, `icon.png`, or `icon.ico` (with a transparent background) next to the script and it replaces the built-in icon. A custom icon won't change color with the Windows theme.

## Build a standalone .exe

```powershell
pip install pyinstaller
pyinstaller --noconsole --onefile --icon icon.ico chatai.py
```

The result is in `dist\`. Expect 150 MB or more, since it bundles Chromium. If you use a custom `icon.svg`, add `--add-data "icon.svg;."`. When running as an exe, autostart points to the exe itself.

## Troubleshooting

- **Nothing happens when launched:** a copy may already be running, and the second one exits silently. End `pythonw.exe` in Task Manager, then run `python chatai.py` to see errors.
- **`No module named 'PySide6'`:** run `pip install PySide6`.
- **Button not visible:** it only appears on a bottom taskbar on the primary monitor. The tray icon still works.
- **Google sign-in blocked (Gemini):** embedded browsers are sometimes rejected. Try removing the `QtWebEngine` part of the user agent:

  ```python
  import re
  ua = self.profile.httpUserAgent()
  self.profile.setHttpUserAgent(re.sub(r"\s*QtWebEngine/\S+", "", ua))
  ```

  Put it right after `self.profile = QWebEngineProfile(...)`. Email sign-in, where a site offers it, is more reliable.
- **Cloudflare check loops:** press `F5` to reload.
- **File uploads:** pin the window first, because the native file dialog can trigger click-outside hiding.
- **Doesn't start after reboot:** open Task Manager → Startup apps and make sure *ChatAI* is Enabled. Windows delays startup apps by about 10 seconds. If you moved the script, run it once from the new location to refresh the startup path.

## Uninstall

1. Right-click the button → **Start with Windows** (untick), then **Quit**.
2. Remove leftovers if you want a clean slate:

```powershell
Remove-ItemProperty "HKCU:\Software\Microsoft\Windows\CurrentVersion\Run" -Name "ChatAI" -ErrorAction SilentlyContinue
Remove-Item "HKCU:\Software\ChatAI" -Recurse -ErrorAction SilentlyContinue
```

Login data and cache are stored in your Windows AppData folder. Delete that folder to sign out of every service.

## Limitations

- Windows only
- Bottom taskbar and primary monitor only
- The button is an overlay on the taskbar, not a native taskbar item, so it only exists while the app is running
- It depends on the websites it embeds. If a site changes its login or blocks embedded browsers, that service may stop working

## Disclaimer

ChatAI is an unofficial wrapper around third-party websites. It isn't affiliated with or endorsed by OpenAI, Anthropic, Google, Z.ai, or Arena. Use of each service is subject to its own terms.

## License

MIT, see [LICENSE](LICENSE).

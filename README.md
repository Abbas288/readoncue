# Read on Cue

Select text and press **Ctrl+Alt+R** to hear it in Swedish or English on Windows 11. The compact player stays on top so you can pause, rewind or change speed without switching apps.

**[Download Read on Cue for Windows 11 x64](https://github.com/Abbas288/readoncue/releases/latest/download/ReadOnCue-Setup.exe)** · [Website and demo](https://abbas288.github.io/readoncue/) · [Release notes and checksums](https://github.com/Abbas288/readoncue/releases/latest) · [Code signing policy](SIGNING.md)

1. Run **ReadOnCue-Setup.exe** and click **Install**. Leave the extras unchecked to get started.
2. Select a paragraph in an app such as Notepad and press **Ctrl+Alt+R**. Keep that app focused while the reader grabs the text.

Setup downloads and verifies about 188 MB for both voices and the audio tools, adds the player to Start and opens it. If the Microsoft Visual C++ runtime is missing, Windows may ask for permission to install it. The installer is unsigned.

You can read selections offline. No Claude account, browser extension, API key or separate Python installation is required.

## Using the player

- **Pause and resume** with Play or Space. Right-click Play and scroll over the speed wheel to change speed without changing pitch. Click the center to reset to 1×.
- **Skip ten seconds** by scrolling over the main Play button. Drag the timeline to seek.
- **Switch sources** by hovering over the arrow or clicking it to cycle. Use **Auto**, **SV** or **EN** in the playback menu to choose the language.
- **If the shortcut is busy**, try **Ctrl+Alt+Shift+R**. Press **F1** in the player to see which shortcut is active.
- **If an app cannot share its selection**, copy the text and press **Ctrl+Alt+U** followed by **Ctrl+V**. This works with copied text from editors that do not support Windows UI Automation.

The interface is in English. See the [player guide](GUIDE.md) for all shortcuts, audio controls and privacy details.

## Optional integrations

You can select these during installation or run Setup again later.

**Claude Code** adds a Stop hook to your user settings, with a backup before editing an existing file. Restart Claude Code in Windows Terminal, finish a prompt and pick the tab in the player. Answers are saved locally as plain text. If local speech fails, Claude responses can fall back to Microsoft speech, including for sources you choose to prefetch.

**The Edge and Chrome extension** adds a right-click action for selected text. Setup opens the extension folder. Open `edge://extensions` or `chrome://extensions`, enable **Developer mode**, choose **Load unpacked** and select that folder. Browser selections use local speech unless you turn on Microsoft fallback in the extension.

## Updates and removal

Quit the player and run the [latest installer](https://github.com/Abbas288/readoncue/releases/latest). Read on Cue reuses the existing installation and data folders. If you use the unpacked browser extension, reload it after upgrading.

To remove the player, open **Settings → Apps → Installed apps** and look for **Read on Cue**. Saved responses and preferences stay on your PC. Remove a manually loaded browser extension in the browser.

[Build and test from source](BUILD.md) · [Privacy](SIGNING.md#privacy) · [MIT license](LICENSE) · [Third-party components](installer/components.txt)

This is an independent community project.

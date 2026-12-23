# Player guide

[Download and install Read on Cue](../README.md)

## Read from another app

Select text and press **Ctrl+Alt+R** while the player is running. Keep the source app in focus. The player reads the selection locally without changing the clipboard. Each new selection replaces **Selection** in the source list. You can return to your previous source to resume playback.

If another app has claimed the shortcut, the player tries **Ctrl+Alt+Shift+R**. Press **F1** in the player to check which shortcut is active.

The app must expose selected text through Windows UI Automation. Password fields, images and some custom editors are unavailable. If a selection is readable only by copying, press **Ctrl+C**, then **Ctrl+Alt+U** and **Ctrl+V** to use the player’s separate Clipboard source.

## What you can do

- Hover over the player arrow to pick a source, or click it to cycle through sources. The chevron at the top left of the list points down to show tools and up to hide them. Right-click the player arrow to open the list with tools visible.
- Pause and resume, jump ten seconds in either direction, and adjust playback from 0.75× to 2× while preserving voice pitch. A ring around Play shows progress once the duration is known.
- Right-click Play to pause, resume, skip or change speed. Scroll over the speed wheel, drag it sideways or click a neighboring speed. Click the center to reset to 1×. Click or drag the timeline to seek within the available audio, even while paused. A time such as **0:20+** means the first 20 seconds are ready and more audio is coming.
- Choose **Auto**, **SV** or **EN** in the same menu. Auto looks for common words and abbreviations locally and picks one voice per response or selection. Ambiguous text defaults to Swedish. Override it for short or mixed text. Overrides apply to the current source, and browser overrides last only for that selection. Switching voices keeps the pause state and elapsed time, though the spoken words at that time may differ.
- Switch Claude tabs or quit and reopen the player. Press Play to resume one of the last 16 unfinished Claude responses. Bookmarks store a source ID, timestamp, text hash and playback position. A changed answer starts at the beginning. Browser positions last only until you quit.
- Enable prefetch per source or turn on autoplay for the selected source. In the download column, a clock means preparing, a play symbol means playback can start, a check means ready and an exclamation mark indicates a failure. Hover for details.
- Select text in Edge or Chrome and choose **Read selection**. Return to the previous source to resume paused audio.
- Copy text from any app, press **Ctrl+Alt+U**, then **Ctrl+V**. The clipboard button in the tools panel does the same. Each paste replaces the previous Clipboard selection. Empty or oversized pastes leave playback alone. To remove a temporary selection and its audio, select it and use the trash icon in the tools panel or press **Delete** on its row.

## Playback speed

Drag left for faster speech or right for slower speech. Release to apply the speed in the center. The wheel stops at 0.75× and 2×. Scrolling over the main Play button still skips ten seconds.

Press **−** or **+** in the player to change tempo and **0** to return to 1×. The player runs FFmpeg's `atempo` filter locally on the original recording. It keeps playing while the new tempo loads. Changing speed does not request new speech. Seeking and bookmarks use the original timeline.

If FFmpeg or the Windows streaming device is unavailable, the player returns to 1× at the current position. Run Setup again to repair the local tools. Manual builds can use FFmpeg on PATH.

## Privacy and voices

The global shortcut queries the focused app only on request. It accepts up to 200,000 UTF-16 code units and discards results if the foreground window or focused control changes during capture. The player reads the clipboard only on a separate paste request. Both sources use local speech only, even when Microsoft fallback is enabled in the browser. The player keeps the text in memory and uses temporary audio files. Delete a source from the list or quit to clear it.

Piper runs locally with NST for Swedish and Lessac for US English. The player can keep one local voice loaded for 30 seconds after a Claude response to speed up the next one. Browser selections use separate processes that close after synthesis.

If local synthesis fails for a Claude response, including when its model is missing, the app sends the failed clip and remaining clips to Microsoft through edge-tts (Sofie for Swedish, Jenny for English). This also applies to background prefetch and autoplay. For browser selections, Microsoft fallback is **off by default** and can be enabled in the extension settings.

The optional Claude Code Stop hook reads the latest answer and may read the session transcript locally. It writes plain text under `%USERPROFILE%\Desktop\Read on Cue`. The app stores preferences, logs and tab associations under `%LOCALAPPDATA%\Read on Cue\state`. Prefetched audio and the temporary browser queue use the same local data directory. Upgrades keep existing folder names and any previous settings under `%USERPROFILE%\.claude\hooks`. The browser extension passes the selection and page title through a Windows Native Messaging host. The widget removes a queued file when it receives it.

## Changing an installation

**Install or update.** Download [the latest installer](https://github.com/Abbas288/readoncue/releases/latest). Quit the player before updating. Setup adds Read on Cue to Start and opens it. Windows may ask to install the Microsoft Visual C++ runtime. The interface is in English.

**Change options.** Rerun Setup with the player closed to add or remove integrations or change sign-in behavior. Setup reuses installed voice files if their checksums match. For an [offline installation](BUILD.md#reusing-verified-downloads), keep the verified downloads next to the installer.

**Claude Code.** Select the integration in Setup, restart Claude Code in Windows Terminal and pick its tab in the player after a response. Setup adds a Stop command to `%USERPROFILE%\.claude\settings.json`. Before changing an existing file, it keeps a sibling `settings.json.reader-*.bak` backup. Setup leaves previous Python hooks in place to avoid duplicate responses. If you have a manual installation, keep its Python environment until you remove the manual command.

**Edge or Chrome.** Select the extension in Setup. Open `edge://extensions` or `chrome://extensions`, enable **Developer mode**, choose **Load unpacked** and select the folder Setup opened. Reload the extension after an update. The browser host preserves an existing registration.

**Uninstall.** Open **Settings → Apps → Installed apps** and remove **Read on Cue**. Saved responses and preferences stay on your PC. Remove the unpacked extension separately in the browser.

## Keyboard controls

Press **Ctrl+Alt+R** in another app to read selected text, or **Ctrl+Alt+U** to bring up the player and use these keys.

| Key | Action |
| --- | --- |
| Space | Play or pause |
| Ctrl+V | Read copied text locally |
| R or click the duration | Show time left at the current speed once the full recording is ready |
| ← / → | Back or forward ten seconds |
| Home | Return to the start of the current recording |
| End | Stop playback and clear the current position |
| A / S / E | Automatic language detection / Swedish / English |
| − / + | Change speed |
| 0 | Reset speed to 1× |
| Tab to the speed wheel | Use ← / → to change speed and Enter or Space to reset it |
| ↓, ↑, Enter | Pick a source and return to the player. Press Space to play. |
| Type a name | Focus a matching source in the list without changing playback |
| Home / End, PgUp / PgDn in list | Move to the first or last source, or move by eight rows |
| ← / → in list | Move between a source and its prefetch control |
| Delete | Remove the focused temporary selection in the source list |
| Shift+F10 | Open sources and tools, or toggle tools while in the list |
| F1 / Esc | Show help or close the menu |

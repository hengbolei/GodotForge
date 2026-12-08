# Installing GodotForge (Beta 0.2.0)

GodotForge is an AI assistant inside the Godot editor. It answers questions about your project, proposes changes for you to review, or builds a feature step by step from a plan you confirm. You see every change first, and every change can be undone.

Expect 15–30 minutes, most of it spent downloading Godot and getting an API key for a model.

## 1. What you need

| Item | Requirement |
|---|---|
| System | Windows 10 or 11, 64-bit |
| Godot | **4.7.2 stable**, the standard build (not .NET). Download it from godotengine.org and unzip it; nothing to install |
| Disk | About 60 MB for the Runtime (installed once per computer, shared by all projects); about 4 MB for the plugin in each project |
| A model (one of these) | A **DeepSeek** API key (sign up at platform.deepseek.com and create one under "API Keys"; pay as you go)<br>An **Anthropic** API key (console.anthropic.com)<br>A **local model**: an OpenAI-compatible service on this computer, such as llama.cpp's `llama-server` (content never leaves the computer) |

You do **not** need to install Python or anything else: the package carries what it needs. GodotForge does not touch the registry or the system environment variables, and does not need administrator rights.

## 2. Install

1. **Unzip** `godotforge-0.2.0-beta.zip`. You get:
   - `install.cmd` / `remove.cmd`: add the plugin to a project, remove it from a project.
   - `addons/godotforge/`: the plugin.
   - `runtime/`: the Runtime and its own Python, which `install.cmd` puts on your computer.
   - `sample/`: a tiny platformer to try it on (see [TESTING.en.md](TESTING.en.md)).
   - These documents; `LICENSE` (GodotForge's MIT license) and `THIRD_PARTY_NOTICES.md` (the third-party components included and their licenses).
2. **Close the project first** (if Godot has it open, the installer stops and tells you).
3. **Add it to the project**: **drag the project folder** (the one with `project.godot`) **onto `install.cmd`**, or double-click `install.cmd` and pick the folder. It will:
   - the first time, install the Runtime into `%LOCALAPPDATA%\GodotForge\app\0.2.0-beta\`. Later projects skip this step.
   - copy `addons/godotforge/` into the project and enable the plugin in `project.godot`.
   - show "完成" (done) at the end. Press any key to close the window.

   Repeat this step for each project you want it in. The API key and the settings are shared by all projects. To start with the sample, drag the `sample` folder onto `install.cmd`.
4. **Open the project with Godot 4.7.2.** The first time, Godot imports the assets; give it a moment. The plugin is already enabled.
5. **Find the GodotForge panel at the top right** (a dock, in the same group of tabs as "Scene" and "Import"). The dot at its top left turns green within a few seconds. Hover over it to see:
   `Runtime: connected (0.2.0-beta) · N files indexed`
   The very first start can take about 10 seconds.

**Language.** The interface follows the editor's language: a Chinese editor gets the Chinese interface, any other language gets English. The model answers in the same language. To choose it yourself, set **Editor Settings › Godotforge › Interface › Language** to `en` or `zh` (turn on "Advanced Settings" to see it) and restart the editor.

## 3. First-time setup

The plugin does not open its settings by itself. While no model service is ready, the top of the panel says "No model service is ready yet" with an **Open settings** button (the ⚙ at the panel's top right does the same).

The settings live in Godot's **Editor Settings**: the button opens Editor Settings at **Godotforge › Settings** (GodotForge switches "Advanced Settings" on for this and puts it back when the dialog closes). Editor Settings is a dialog: while it is open you cannot use the GodotForge panel, so close it when you are done.

There, click **🔑 Model service and API key…** to get the "Get started with GodotForge" card:

1. **Model service**: choose the service to use.
   - Cloud (DeepSeek / Anthropic): paste the API key into the box and click "Save". The key goes straight into Windows Credential Manager (named like `GodotForge:DEEPSEEK_API_KEY`), never into the project or any file, and the box is cleared at once. "Ready to use." means it worked.
     - If you already provide the key in an environment variable (such as `DEEPSEEK_API_KEY`), skip this; the card says the key is read from the environment.
   - Local: start your local service first, for example `llama-server -m model.gguf --host 127.0.0.1 --port 8080`. Then enter the address (such as `http://127.0.0.1:8080/v1`) and the model name on the card and click "Save and check". Only addresses on this computer are accepted.
2. **Sending this project's content**: with a cloud model, your questions and the related project content are sent to that service. Choose:
   - Allow, confirming the first time each cloud model is used (the default).
   - Allow, redacted before sending: strings that look like keys, email addresses and local paths are replaced.
   - Forbid, local models only.
3. **Autonomy**: by default every change asks you first. You can leave it.
4. Click **Done**, close Editor Settings and go back to the conversation. You can come back any time through the ⚙ at the panel's top right (or Godotforge › Settings in Editor Settings) → **🔑 Model service and API key…**.

## 4. Check that it works

Ask something in the box at the bottom of the panel, for example "Which scenes does this project have?", and press Enter or click "Send" (Shift+Enter starts a new line).

- With a cloud model, the first time a card with an orange edge asks whether content may be sent to that service. Click "Allow and send" (or press 1 / Enter).
- When the answer starts appearing word by word, the installation works.

Next, try the three permission levels with [TESTING.en.md](TESTING.en.md).

## 5. Troubleshooting

| What you see | What to do |
|---|---|
| `install.cmd` says "失败：…" (failed) | Follow the message: close the project in Godot if it is open; pick the folder that holds `project.godot` if you chose the wrong one; if another open project is using the Runtime, close all Godot projects first |
| Double-clicking `install.cmd` flashes a window, or security software blocks it | In the package folder, right-click → Open in Terminal, and run `powershell -ExecutionPolicy Bypass -File install.ps1 -Project "your project folder"` |
| GodotForge is not in the plugin list | Check the folder depth: it must be `project/addons/godotforge/plugin.cfg`, not `addons/godotforge/addons/...` or `godotforge-0.2.0-beta/...`. If you copied the plugin by hand, still run `install.cmd` once, or the panel says it cannot find the Runtime |
| The panel says "Runtime 0.2.0-beta not found: run install.cmd from the release package" | The Runtime is not on this computer yet (for example, the plugin was copied by hand): drag the project onto `install.cmd` once |
| The dot stays orange or red, and the line under the input says "starting…" or "offline (…)" | Wait 20 seconds; if nothing changes, close and reopen the project. Please attach the reason in brackets and the newest log in `%LOCALAPPDATA%\GodotForge\logs\` to your feedback |
| The dot is orange and the tooltip says "project index unavailable" | The plugin's editor extension did not load. Everything works, but finding files is slower. Make sure Godot is 4.7.2 standard, and attach the lines starting with GodotForge from the "Output" panel to your feedback |
| A model is grey in the list | Hover over it to see why; usually there is no key yet, or the local service is not running. Set it up under ⚙ → 🔑 Model service and API key… |
| Security software blocks something | The plugin starts its own `python.exe` on this computer and talks to the editor over the loopback address (127.0.0.1); it does not listen to the outside. Allow it if blocked, and tell us which software it was |

## 6. Uninstall

See [UNINSTALL.en.md](UNINSTALL.en.md): drag the project onto `remove.cmd` to remove it from that project; cleaning up the key, the Runtime and the data folder is optional.

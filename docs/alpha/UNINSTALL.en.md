# Uninstalling GodotForge and cleaning up (Beta)

GodotForge installs no system components, does not touch the registry and does not set system environment variables. The plugin lives in each project's `addons/godotforge/` folder; the Runtime and its own Python live in your data folder `%LOCALAPPDATA%\GodotForge\app\`, shared by all projects.

## 1. Remove it from one project

1. Close the project (the Runtime quits with the editor).
2. Drag the project folder onto **`remove.cmd`** from the package (or double-click it and pick the project). It deletes `addons/godotforge/`, disables the plugin in `project.godot`, and removes the runtime probe's autoload `GodotForgeProbe` if you installed it. The shared Runtime stays, so other projects keep working.
   - Without `remove.cmd`: in Godot, **Project → Project Settings → Plugins**, disable GodotForge (the probe's autoload goes with it), close the editor, and delete the `addons/godotforge/` folder.
3. The project may also have these files; handle them as you like:

| File | Where it comes from | What to do |
|---|---|---|
| `godotforge.toml` | You changed this project's sending, autonomy or budget in the Dock | Delete it if you no longer need it; keep it if your team shares these settings |
| `GODOTFORGE.md` | Project conventions you wrote yourself | Your file, your call |
| `.godot/godotforge/` | A temporary folder for batch changes | Safe to delete (`.godot/` is never committed anyway) |

GodotForge leaves no markers in your scripts, scenes or resources. Changes the AI made are ordinary changes; whatever you committed stays.

## 2. Clean up your own data (optional)

This data belongs to your Windows account and is shared by all projects. Clean it up only when you no longer use GodotForge in any project.

**API keys** are kept in Windows Credential Manager, under names that start with `GodotForge:`, such as `GodotForge:DEEPSEEK_API_KEY`. Delete them in any of these ways:
- before uninstalling, in the panel: ⚙ → 🔑 Model service and API key…, choose the service, click **Delete**;
- open **Control Panel → Credential Manager → Windows Credentials** and delete the entries under "Generic Credentials" that start with `GodotForge:`;
- a key you provide in an environment variable (such as `DEEPSEEK_API_KEY`) is yours to manage; GodotForge never changes it.

**The data folder** `%LOCALAPPDATA%\GodotForge`: type this path into File Explorer's address bar to open it, then delete the whole folder. It holds:

| Folder / file | Contents |
|---|---|
| `projects/` | Each project's conversations, audit records, change history, and the record of what was sent (the latest content sent to cloud models) |
| `logs/` | Runtime logs (never containing API keys) |
| `app/` | The shared Runtime and its own Python, one folder per version (about 60 MB) |
| `runtime/` | Discovery files of running Runtimes |
| `profiles/` | Local notes on what each model can do |
| `settings.json` | The local model address entered during setup |

**Editor settings**: GodotForge keeps a few entries in Godot's Editor Settings: the chosen model (`godotforge/provider/selected`), whether setup is done (`godotforge/setup/done`) and the interface language (`godotforge/interface/language`). They do not affect other plugins. You can leave them, or delete the `godotforge` section in **Editor → Editor Settings** with "Advanced Settings" on.

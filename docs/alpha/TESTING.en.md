# Trying GodotForge (Beta 0.2.0)

Thank you for trying it. This guide walks you through the three permission levels on the sample project `sample/` from the package, in about 20 minutes. After that, use it freely in your own projects, and tell us how it went with [FEEDBACK.en.md](FEEDBACK.en.md).

Installation is in [INSTALL.en.md](INSTALL.en.md). Below, the plugin is assumed to be installed in `sample/` and set up.

## The sample project

A tiny platformer: a player (arrow keys to move, Space to jump), coins, an enemy and a HUD that shows the score. **It has a deliberate bug: the player does not move at all.**

## Using the panel

From top to bottom:
- **The top row**:
  - On the left: the connection state (a green dot when connected; hover for details) and the conversation's name (the first thing you said in it).
  - On the right: ⚙ settings, 🕘 past conversations, + new conversation.
  - + starts an empty conversation and keeps the old one; 🕘 lists this project's past conversations, and clicking one takes you back to it so you can carry on. You cannot switch while the AI is working or a card is waiting for you.
- **The conversation**: ❯ is what you said, then the AI's answer; ⎿ lines say what it looked at or proposed.
- **Cards in the conversation**:
  - When the AI needs a decision, a small card with an orange bar on its left appears at the end of the conversation.
  - Options are one per row and numbered; ❯ marks the recommended one, or the one that moves things forward. Click it, press its number, or press Enter for the ❯ row.
  - Several questions are asked one at a time ("question 2/4"): choosing an answer moves to the next one, "‹ Previous" goes back, and the last answer sends them all.
  - Files, pros and cons, tests and other details are under "Details ▸".
  - A decision you made shrinks to one line in the conversation. Applied change groups have "Undo this change group".
- **The input box**:
  - Two and a half lines tall at first; it grows from the third line, up to five and a half, then scrolls.
  - Its bottom row holds the permission level (Manual / Plan / Auto), the model, ✓ Validate (checks a copy of the project; the results appear in the conversation) and the send button.
  - Enter sends, Shift+Enter starts a new line, Shift+Tab switches the level.
  - While the AI works, the send button turns into "Stop"; Esc does the same.
- **Settings**: ⚙ opens Godot's Editor Settings at **Godotforge › Settings**: model service and API key, how content is sent, permission to run project code, the runtime probe, autonomy and budget. Editor Settings is a dialog: close it when you are done to use the panel again.

## The three permission levels

There is one way of working for now: say what you want done, and the AI reads the project, changes code and scenes, and validates the result in a copy of the project. The levels differ in how much it asks you first:

| Level | What you decide | Good for |
|---|---|---|
| Manual | You see every change group first and it takes effect only when you click "Apply"; no plan needed | Small changes you want to check one by one |
| Plan (default) | The AI asks its design questions together on one card, then proposes a plan for you to confirm; after that, changes within the plan take effect directly | Most features |
| Auto | It leaves you alone: the plan is confirmed automatically, changes take effect directly, and it validates and repairs its own work (up to 3 rounds) | Small tasks you trust it with |

At every level:
- changes to project.godot, autoloads, or writes to several scenes at once still ask you;
- deleting files is still forbidden;
- sending content to a cloud model for the first time still needs your confirmation;
- every change can be undone.

Running project code (validation, running the game):
- Manual: asks you the first time in each session.
- Plan: asks you, and you can choose "Always allow in this project" (revoke it later in ⚙).
- Auto: does not ask.

### 1. Manual: fix the player not moving (about 5 minutes)

1. Choose **Manual** under the input box and type: `Why doesn't the player move? Fix it`, then press Enter.
2. The AI looks at the scene and the scripts, points at `velocity = Vector2.ZERO` in `scripts/player.gd`, and proposes a change group.
3. A change group card appears. Click "diff" next to each item to see the full change in the bottom panel, then click **Apply** (or press 1). The changed lines are marked next to the line numbers in the script editor. If the card says "⚠ May not be Godot 4 syntax", GodotForge checked the engine's API reference and found something suspicious (old Godot 3 syntax, or a member the class does not have). It is only a warning; you can still apply after looking.
4. Press F5 to run the game and check that the player moves left and right and jumps. Try **Undo this change group**, then do it again.

You can also start without the input box: select a few lines in the script editor, right-click → **GodotForge: Fix this**; or right-click a node in the scene tree → **GodotForge: Explain**. Shortcuts: Ctrl+Alt+Q explains the current selection, Ctrl+Alt+A changes it.

### 2. Plan: add a double jump (about 10 minutes)

1. Choose **Plan** and type: `Add a double jump: the player can jump once more in the air, and it resets on landing`.
2. After reading the project, the AI hands you what needs deciding (such as the height of the second jump, or whether it needs an effect), one question at a time: choose an option to go to the next question, press Enter for the recommended one, or choose "Other (write your own)…".
3. A plan card appears: check that the steps make sense and click **Confirm the plan**, or "Request changes" if it is not right.
4. The AI then works through it on its own, and the changes take effect directly. You are asked again only for changes outside the plan, or changes to project.godot.
5. The first validation asks whether it may run project code; you can choose "Always allow in this project". When it is done, run the game and try it. Click the conversation's name at the panel's top left → 📄 Audit report for this conversation to see the request, the plan, every change, which model was used and what it cost.

### 3. Auto: tune a value (about 3 minutes)

1. Choose **Auto** (the hint line turns orange as a reminder) and type: `Raise the player's move speed to 300`.
2. The AI writes the plan, makes the change and validates it without asking you anything; the conversation shows what it did and which choices it made.
3. If it is not right, undo the change group, or switch back to "Plan" and start again.

### More to try

- **The running game**: after ⚙ → Running game → "Install the probe…", the AI can observe games run from the editor; ask, for example, `Run the game, jump once, and tell me how high the jump is`. The probe only works when the game runs for debugging from the editor, and exported games do not include it.
- **Errors**: break a line of code on purpose; an error list appears in the panel. Click "Fix this error".
- **Sending**: ⚙ → "See the last content sent" shows what was actually sent to the cloud model.
- **Autonomy**: ⚙ → Autonomy and budget lets you set a kind of action to "auto", or "forbid" it.

## Known limits (Beta)

- Windows and Godot 4.7.2 standard only; designed for GDScript projects, C# scripts are untested.
- The AI reads and writes text: scripts, scenes, project settings. It does not edit binary assets such as images, audio or models.
- Answer quality depends on the model. The small local model we tested (Qwen3.5-4B) answers questions and makes simple fixes, but rarely finishes tasks that need a multi-step plan; use a cloud model for those. When a model goes in circles (the same reads or the same errors again and again), GodotForge stops and says why.
- The models tested against our evaluation are DeepSeek (`deepseek-chat`) and the local Qwen3.5-4B. Anthropic and other services can be chosen but were not evaluated the same way, so results may differ.
- The interface is in English and Chinese. Everything you see follows that language, the audit report and the installer included (the installer follows the Windows display language). Only text that the model alone reads stays Chinese; the model still replies in your language. The sample game's score label follows the system language.

## Feedback

When you are done, please fill in [FEEDBACK.en.md](FEEDBACK.en.md). If something went wrong, please attach:
- the newest log file in `%LOCALAPPDATA%\GodotForge\logs\` (logs never contain API keys);
- the audit report of the conversation: click the conversation's name at the panel's top left → 📄 Audit report for this conversation. It appears in the bottom panel; copy it from there. Please add "Copy session ID" from the same menu as well.

Look through attachments yourself first, to make sure there is no project content you would rather not share.

# MultiAgent

A coding agent for free-tier API providers, with as many API keys per provider as you have. **Gemini acts as the
dispatcher**: for every task it looks at which models can take a request right now, rewrites the task as a clear
brief and picks the model and the thinking level. When that model runs out of quota, Gemini is asked again. All
models share one conversation, so a task can move from one model to another half way through. MultiAgent tracks the
quota of **every key on every model separately**, shows it live, and gives you a full-screen terminal app, a plain
line mode and a local web dashboard.

Providers: Google AI Studio (Gemini), NVIDIA, Groq, Cerebras, OpenRouter, OpenCode, Hugging Face and Mistral, or
anything else that speaks the OpenAI chat API. There is no fixed order: no provider or model comes "first".

## Install

Needs Python 3.9 or newer. Extract the zip to a folder you will keep.

### Linux, macOS (not tested), WSL

```
cd MultiAgent
./add-to-path.sh          # its one question is about the private environment (below): -y answers yes, -q no
```

Then open a **new** terminal and type `multiagent` (start in the current folder) or `multiagent -w ~/project`.
`./add-to-path.sh remove` undoes it. What the script does, and only inside your home folder:

- links `bin/multiagent` into `~/.local/bin` and, if that folder is not on your PATH, adds it with a marked block
  in `~/.bashrc` / `~/.zshrc` / `~/.profile` (or `~/.config/fish/conf.d/multiagent.fish`). Your startup file is
  copied to `~/.config/multiagent/backups/` first;
- if the Python packages are missing it **asks** whether to make a private environment
  (`~/.local/share/multiagent/venv`; with `-q` it only prints the commands). Recent Debian, Ubuntu and Fedora refuse
  `pip install` into the system Python ("externally-managed-environment"), so this is the way that works there.
  `remove` leaves your settings, keys and that environment alone.

If your unzip tool dropped the executable bit: `chmod +x bin/multiagent add-to-path.sh`, or run `sh add-to-path.sh`.
Without the script: `python3 -m pip install -r requirements.txt`, then `python3 -m multiagent -w /path/to/project`.
To force one Python, set `MULTIAGENT_PYTHON=/path/to/python`.

**Linux details.** Commands the agent runs use `bash`, `zsh`, `fish` or `sh` (and PowerShell if `pwsh` is
installed); `/shells` lists what was found and `-s zsh` picks one. A command that runs out of time is stopped
together with everything it started. Screenshots use `grim` (Wayland) or `scrot`, `maim`, `import`,
`gnome-screenshot`, `spectacle` (or `pip install mss`); on a machine with no display (SSH) `/screen` says so.
Voice input needs `pip install sounddevice` and PortAudio (`sudo apt install libportaudio2`). Settings live in
`~/.config/multiagent/` (or `$XDG_CONFIG_HOME/multiagent`; `MULTIAGENT_HOME` overrides both). The app is laid out
for terminals as small as 80x24.

### Windows

Install Python from python.org and tick **Add python.exe to PATH**. Then double-click **`add-to-path.cmd`**: it puts
the `bin` folder on your *user* PATH (never the system PATH), saves your old PATH to
`%USERPROFILE%\.config\multiagent\path-backup.txt` first, and offers to install the packages. Open a **new** Command
Prompt, PowerShell or Windows Terminal window and type `multiagent` or `multiagent -w C:\path\to\project`.
`add-to-path.cmd remove` undoes it; `/q` skips every question. Windows may warn about a `.cmd` file from a
downloaded zip (SmartScreen: "More info" > "Run anyway", or right-click the zip > Properties > **Unblock** before
extracting). Both `.cmd` files are short plain text. Commands run in `cmd`, `powershell` or `wsl`.

### Options

`-w` project folder (default: the current one) · `-m provider/model` use one model · `-e auto|off|low|medium|high|xhigh|max`
thinking level · `--theme NAME` colour scheme · `--mode code|ask|chat` · `-s SHELL` · `-y` auto-approve · `--resume`
· `--plain` line mode · `--web` dashboard · `-c FILE` config · `--init-config` · `--version` · `--help`.
A one-shot task or command runs and exits: `multiagent "add a retry to fetch_all in client.py"`, `multiagent /models`.

## First run: add your API keys

On first start the **Settings** page opens on **API keys**. Pick a provider on the left, paste a key, press
**Add**. Keys work at once. Paste several at once (spaces, commas or new lines) and add as many as you have for one
provider; each is tracked separately. Environment variables work too and show as read-only:

| Provider | Variables (a second key: `_2`, `_3`, ...) | Get a key at |
|---|---|---|
| Gemini (Google AI Studio) | `GEMINI_API_KEY` | aistudio.google.com |
| NVIDIA | `NVIDIA_API_KEY` | build.nvidia.com |
| Groq | `GROQ_API_KEY` | console.groq.com |
| Cerebras | `CEREBRAS_API_KEY` | cloud.cerebras.ai |
| OpenRouter | `OPENROUTER_API_KEY` | openrouter.ai |
| OpenCode | `OPENCODE_API_KEY` | opencode.ai |
| Hugging Face | `HF_TOKEN` | huggingface.co/settings/tokens |
| Mistral | `MISTRAL_API_KEY` | console.mistral.ai |

A key that looks like it belongs to another provider (a `gsk_...` key under Gemini) is still saved, with a note.
**You need a Gemini key for the dispatcher.** Without one (or while Gemini is limited) simple local rules choose the
model instead, and everything else works the same.

## Which of these are really free?

You asked for free APIs, so here is what each provider's own documentation said in December 2026. I could not try
any of them with a real key, so treat this as what the docs promise, and expect to adjust a model id or a limit.

| Provider | Plan | What to expect |
|---|---|---|
| Gemini | free | Some models only. The free quota belongs to the Google Cloud project, not the key: keys from one project share it. Resets at midnight Pacific. Google no longer publishes per-model free limits, so the limits in MultiAgent are cautious **placeholders**. |
| NVIDIA | free | For development; about 40 requests a minute for the whole account, shared by all models. |
| Groq | free | Small per-model limits (requests, tokens, daily). |
| OpenRouter | free | Models whose id ends in `:free`: 20 requests a minute and 50 a day for **all** of them together (1000 a day after you have bought $10 of credit; raise `rpd` if you have). |
| Cerebras | trial | Its docs describe a free **trial**: $5 of credit for 30 days, and a verified payment method. |
| Mistral | unclear (credits) | Its docs say API calls on the free plan fail with HTTP 402 until you add credits; its help centre still describes a free *Experiment* plan (verified phone number, no card; requests may be used for training). They disagree. Try a key: a 402 parks that key for six hours. |
| Hugging Face | needs credits | Free accounts get no inference credits; PRO or bought credits are needed. |
| OpenCode | app only | Its docs say the free chat models work only inside the OpenCode app; paid models and the Go plan work from other clients. Expect the free ones to be refused here: a refused model is paused for a while and the others carry on. For paid or Go models, put their ids in a config file (`--init-config`; for Go set `base_url` to `https://opencode.ai/inference/go/openai/v1`). |

So today four providers are clearly free to call from a program (Gemini, NVIDIA, Groq, OpenRouter `:free`), and
Mistral may be a fifth. `/providers` shows each plan next to its keys. A key the provider rejects (401) is marked
dead on every model; a key that needs credits (402) is left alone on every model for six hours; a limit (429) stops
that key on that model until it resets (on all of the key's models where the provider's allowance is shared, as on
NVIDIA and OpenRouter); a server error pauses that key on that model for a few seconds; a request the provider
refuses outright (an unknown model id, say) pauses the model for ten minutes. Real remaining quota is learned from
`x-ratelimit-*` headers where a provider sends them.

## How a task is routed

1. You type a task. If the model is on **Auto** (the default), the dispatcher is asked, using a small Gemini model
   (`gemini-3.5-flash-lite`, then the next of `dispatcher.models` that has quota).
2. It sees the models that can take a request right now (name, size and traits, thinking levels, free capacity),
   and answers with the model, the thinking level, a short reason and, if briefs are on, your task rewritten as a
   clear brief (goal, constraints, what "done" looks like; file names and numbers kept). The model that does the work
   gets the brief **above your own words**, which stay in the message.
3. The chosen model works through the task, including every tool step, and stays on it.
4. If it hits its limit or fails, the dispatcher is asked again with the list of what already failed, and the new model
   continues from the **same conversation** (it sees everything so far, tool results included). A message such as
   "ok, go on" (under 12 characters) stays with the model that was working.
5. If Gemini has no key, is itself limited, or gives an answer that cannot be used, local rules choose: the model size
   that fits the job, thinking models for hard tasks, code models for code, and spreading the load by free capacity.
   Two bad answers in a row switch the dispatcher to local rules for two minutes.

Pin a model (`/model gemini/gemini-3.6-flash`, F2, or Settings) and the dispatcher is not asked at all. With
**auto-switch** off a pinned model also stays put when limited and waits for its quota instead.

`/dispatch` shows who is choosing, `/dispatch last` shows the last decision and the brief that was sent, `/dispatch off`
turns the dispatcher off, and `/dispatch rewrite off` keeps the choosing but sends your words unchanged.

**What the dispatcher is sent.** To your Gemini key: the request **as you typed it** (up to 3000 characters), up to
the last 1500 characters of the conversation (your earlier messages as typed, and the replies), the mode, whether an
image is attached, and the list of models. The contents of `@files`, images, screenshots, command output and tool
results are **not** sent. Everything else the task needs goes to the model that does the work, as with any coding
agent. If that is not acceptable, run `/dispatch off`.

**What it costs.** The dispatcher's own question is a Gemini request and uses Gemini's free quota like any other (one
per task, one more each time a model has to be replaced). It runs at the lowest thinking level and is capped at 700
tokens.

## Thinking levels

The levels are `low`, `medium`, `high`, `xhigh` and `max`. With **auto** (the default) the dispatcher picks one for
each task (the local rules pick low, medium or high). To force one use `/effort high` (or F3, or Settings);
`/effort off` sends none. Every model has its own capacity: a model gets the level that was asked for if it has it, else its
highest level below that (its lowest if all of its levels are higher). A model with no thinking levels is sent
nothing. `/models` shows each model's levels. Where nothing is known a model is taken to have `low` to `high`. The
built-in setup is more exact: OpenRouter models take all five, so **`xhigh` and `max` only reach OpenRouter models until
you say otherwise**; Gemini and gpt-oss (wherever it runs) take `low` to `high`; Gemma, Llama, Qwen, DeepSeek and
Mistral models and everything on NVIDIA and OpenCode are sent no level. Providers do not publish this per model, so
write the exact levels you know in a config file (`efforts`, `effort_param`). A model that refuses the setting anyway is
retried without it.

## Using it

Type a task and press Enter; more prompts queue while it works. `@file.py` attaches a file (up to 40,000 characters),
`@shot.png` an image. Click the top bar or use the keys: `F2` model · `F3` thinking · `F4` shell · `F5` auto-approve ·
`F6` wider monitor · `F7` mode · `F8` voice · `F9` screenshot · `F10` settings · `Esc` cancel · `Ctrl+P` command
palette · `Ctrl+T` next tab. The right panel shows live **Quota** per model, every **Keys** slot, router **Events**,
file **Changes** and the **Plan**. Where a provider counts all of a key's models together (NVIDIA, OpenRouter) every
model's bars show that shared allowance. The top bar shows the dispatcher (`on`, `local` or `off`), model, thinking
level and mode.

Modes: `code` (read, edit, run, web, screen), `ask` (read-only questions), `chat` (no tools). File writes, commands, web
access and screenshots ask for approval unless auto-approve is on.

### Commands (`/help` lists them with usage)

- **Conversations:** `/new` start a fresh conversation (the current one is kept) · `/session` list your conversations in
  this workspace · `/session 2` open one · `/session delete 2` · `/resume` the last one · `/export [file]`
- **Models, thinking, mode:** `/model` `/models [refresh]` `/effort` `/dispatch` `/switch` `/mode` `/shell` `/shells`
  `/auto` `/chat`
- **Info:** `/status` (dispatcher, model, thinking level, what can run now) · `/theme [name]` · `/settings [model|keys|security]`
  · `/providers` · `/limits` · `/keys` · `/usage` · `/web` · `/help`
- **Work:** `/btw <question>` a side question answered from the conversation without touching it · `/plan <task>` then
  `/go` · `/research <topic>` a sourced web report saved to `.multiagent/research/` · `/ask` `/explain` `/review`
  `/fix` `/test` `/init` · `/undo` `/diff` `/compact` · `/queue`
- **Screen, images, voice:** `/img` `/screen` `/voice` `/speak` `/say`
- **Keys:** `/disable gemini 2` · `/disable groq` · `/enable groq [all]` (see below)

Conversations are saved per project folder in `.multiagent/` (add it to `.gitignore`). `/new` keeps the old one;
nothing is thrown away until you delete it. Your own commands: put `NAME.md` in `.multiagent/commands/` inside the
project (or in the settings folder's `commands/`); `$ARGS` is replaced by what you type after the command, and
`/reload` picks up changes.

## Colour schemes

`/theme` (or Settings > Model > Colours, or `--theme`) switches the whole app and the dashboard at once:
**midnight** (default), **daylight** (light), **nord**, **dracula**, **gruvbox**, **solarized** (light) and **contrast**
(white on black). Every text colour in every scheme passes the WCAG AA contrast ratio (4.5:1) against its background;
`contrast` passes AAA (7:1).

## Settings (F10, Ctrl+O, `/settings`, or the ⚙ chip)

| Tab | What it does |
|---|---|
| **Model** | **Dispatcher** on/off, **Briefs** on/off, **Auto-switch**, **Thinking** level, **Shell** and **Colours**. Below: every model (grey = no key, or disabled). Pick one to use only that model, or pick **Auto**. Type `provider/model-id` into the box and press **Add** for a model that is not listed (`gemini/gemini-3.6-flash`); **Remove** takes away one you added yourself; **Refresh models** asks the providers what they offer today. |
| **API keys** | One list per provider. Add, Replace, Remove (press twice to confirm), ▲ Up / ▼ Down, **Disable key / Disable provider**, **Show keys / Hide keys** (hidden by default). *Key rotation*: **Balanced** uses the key with the most quota left; **In order** uses key #1 until it is limited, then #2. Enter on a dead key tries it again. |
| **Security** | Optional password. With one set, saved keys are encrypted and MultiAgent asks for it on start (Esc skips: only environment-variable keys are then available). Without one, keys are plain text in your settings folder. A forgotten password cannot be recovered. |

Everything you choose here, in a command or in the dashboard goes through the same code, so the three always agree,
and it is remembered between runs in the settings folder (`~/.config/multiagent/`, `%USERPROFILE%\.config\multiagent\` on
Windows, or `MULTIAGENT_HOME`). If `settings.json` cannot be read a copy is kept as `settings.json.broken`, you are told, and
defaults are used. For one-shot and `--plain` runs with a password set, enter it at the prompt or set
`MULTIAGENT_PASSWORD` (commands the agent runs never receive that variable).

## Switch a key or provider off

A key or provider you disable stays in your list but is never used until you enable it again (Settings > API keys, or):

```
/providers                 every provider and key (keys stay masked) with its plan and state
/disable gemini 2          disable key #2 of gemini (the numbers /providers shows)
/disable groq              disable the whole provider; a short unique prefix such as /disable gr is enough
/enable groq               enable the provider again (keys you switched off one by one stay off)
/enable groq all           enable the provider and every one of its keys
```

Disabled keys show as `disabled` in the monitors and the router skips them. The choice is remembered and also works for
keys that come from environment variables or a config file. It is stored only as one-way fingerprints, never as key
text. If the model you pinned can no longer run because of it, MultiAgent goes back to Auto and tells you.

## The list of models

Each provider starts with a few model ids that were current in December 2026. Providers that can list their models
(NVIDIA, Groq, Cerebras, OpenRouter's `:free` ones) are asked what they offer today; the answer is kept for 12 hours,
`/models refresh` asks again, and `--plain` mode refreshes an old list in the background at start. A one-shot run
never waits for the network and uses the saved list. Models you add by hand are never hidden by a refresh.

## Config file (optional)

MultiAgent runs without one, using the built-in providers. To change limits, models, base URLs or add a provider run
`multiagent --init-config`: it writes `multiagent.json` into the current folder, which MultiAgent uses whenever you start it
there (a `config.json` in the settings folder applies everywhere). Either replaces the built-in setup. Keep API keys out of it. Per provider
you can set `limits` (per key *and* per model: `rpm`, `rpd`, `tpm`, `tpd`, `concurrent`), `shared_limits` (one allowance for
all the key's models, as OpenRouter and NVIDIA have), `reset_tz`, `models`, `discover`, `efforts`, `effort_param`,
`vision_models`, `base_url`, `headers` and `type` (`openai` or `anthropic`). Other sections: `dispatcher` (which Gemini
models choose), `agent` (`models` is a list of patterns that says which models may be used, never an order),
`media` (voice input, extra HTTP media tools), `search` and `web.port`. The numbers shipped are starting points:
copy the real limits and model ids from each provider's dashboard.

## Web dashboard

`multiagent --web` or `/web` starts a dashboard on `127.0.0.1` and prints a link with a random token (every request needs
it; nothing outside your computer can reach it). It shows the same quota, keys and events, and lets you change the model,
thinking level, dispatcher, briefs, colour scheme, mode and auto-switch, cancel a run and revive a key.

## Good to know

- **Not tried against the real provider APIs.** The routing, limits, errors and the whole task flow were tested with
  fake providers (hundreds of tests); model ids and limits come from each provider's documentation. Expect to fix one.
- Windows (including the two `.cmd` files) and macOS have not been run; Linux was tested with bash, and the installer
  with a stubbed Python and a real private environment. The zsh and fish startup-file paths were not run in those shells.
- No token streaming (replies appear when complete). `/undo` only tracks edits made through the file tools.
- The password feature uses scrypt + HMAC-SHA256 from Python's standard library (not an audited crypto library). It
  keeps casual readers out of your key file; it is not a substitute for disk encryption.
- A project file named like a Python package (`requests.py`, say) cannot shadow MultiAgent's own imports: the launcher
  takes the current folder off Python's search path.

Updated 2026-10-28

<div align="center">
<img src="https://github.com/arc2898/multiagent/blob/master/icon.png" alt="MultiAgent" width =128 height =128 />

# MultiAgent
</div>

### A multi-provider coding agent powered by free-tier API access

![Platform](https://img.shields.io/badge/Platform-Linux%20%7C%20Windows%20%7C%20macOS-567A55)
![Models](https://img.shields.io/badge/Models-Multi--provider-7EA66A)
![Interface](https://img.shields.io/badge/Interface-Terminal%20%7C%20Web-8A9B70)
![Python](https://img.shields.io/badge/Python-3.9%2B-3776AB)

One conversation. Multiple models. Automatic routing. Shared context. Continuous work.

## Overview

MultiAgent is a multi-provider coding agent that connects to multiple AI API providers and uses their available models to complete development tasks.

Gemini acts as the dispatcher in automatic mode. It evaluates available models, selects an appropriate model and thinking level, and rewrites tasks into structured briefs when enabled.

When a model reaches its quota or fails, the dispatcher selects another available model. The replacement continues within the same conversation, retaining previous messages and tool results.

MultiAgent tracks quota independently for every API key and model, supports multiple keys per provider, and provides a full-screen terminal interface, plain line mode, and a local web dashboard.

Supported providers include Google AI Studio (Gemini), NVIDIA, Groq, Cerebras, OpenRouter, OpenCode, Hugging Face and Mistral, alongside compatible OpenAI chat API endpoints.

> **Scope:** MultiAgent is an API-based coding agent, not an AI model host. You provide your own API keys. Provider quotas, pricing, model availability and access restrictions remain controlled by the respective providers.

## Key features

1. **Multi-provider model access**
   - Connect multiple AI providers in one application.
   - Add multiple API keys per provider.
   - Use custom OpenAI-compatible endpoints.
   - Discover available models where supported.

2. **Intelligent task dispatching**
   - Gemini evaluates available models and selects one for each task.
   - Automatically chooses a suitable thinking level.
   - Rewrites tasks into structured briefs.
   - Re-dispatches tasks when a model runs out of quota or fails.
   - Falls back to local routing rules when Gemini is unavailable.

3. **Shared conversation context**
   - Keep one conversation across different models.
   - Preserve previous messages and tool results during model switching.
   - Continue tasks without manually transferring context.
   - Maintain separate conversations per project.

4. **Live quota monitoring**
   - Track every API key independently.
   - Monitor model-specific limits and remaining capacity.
   - Handle rate limits, authentication failures and provider errors.
   - Support balanced and sequential API key rotation.

5. **Coding agent capabilities**
   - Read and edit project files.
   - Execute shell commands.
   - Access web resources.
   - Capture screenshots.
   - Attach source files and images.
   - Plan, research, review, fix and test code.

6. **Multiple interfaces**
   - Full-screen terminal interface.
   - Plain line-based mode.
   - Local web dashboard.
   - Shared settings and model state across interfaces.

7. **Customizable configuration**
   - Configure models, providers and API limits.
   - Set custom API endpoints.
   - Choose thinking levels and shell environments.
   - Switch between multiple colour schemes.
   - Add custom commands.

8. **Privacy and security controls**
   - Store settings and API keys locally.
   - Optionally encrypt saved API keys with a password.
   - Disable individual keys or entire providers.
   - Require approval for file writes, commands and other sensitive operations.

## Project information

| Property | Details |
|---|---|
| Project | MultiAgent |
| Application type | Python coding agent |
| Python requirement | Python 3.9+ |
| Interface | Terminal, plain mode and web dashboard |
| Authentication | Provider API keys |
| Storage | Local configuration and project files |
| Build system | No separate build system |
| Dependencies | Python packages in `requirements.txt` |
| Model routing | Gemini dispatcher and local fallback |
| Conversation storage | Project-local `.multiagent/` |
| Dashboard | Localhost |
| API compatibility | OpenAI chat API and supported provider APIs |

## How MultiAgent works

### Providers and API keys

MultiAgent connects to multiple API providers through their respective API endpoints.

Each provider can have multiple API keys. Every key is tracked independently, allowing the application to distribute requests across available capacity.

API keys can be entered through Settings or supplied using environment variables.

### Intelligent dispatching

When automatic model selection is enabled, Gemini evaluates the available models and selects one based on the task requirements and current capacity.

The dispatcher considers:

- Model capabilities and size.
- Available thinking levels.
- Current quota availability.
- Models that have previously failed.
- Available provider capacity.

It can also rewrite the original request into a structured brief containing the goal, constraints and expected outcome.

### Automatic model switching

When a selected model becomes unavailable, MultiAgent asks the dispatcher to select another model.

The replacement model continues from the existing conversation, including previous messages and tool results.

If the dispatcher is unavailable, local routing rules select a suitable model based on task complexity, model capabilities and available quota.

### Quota management

MultiAgent tracks API usage and handles provider responses independently.

- **401:** Marks the affected key as invalid.
- **402:** Temporarily parks the key.
- **429:** Pauses the affected key and model according to provider limits.
- **Server errors:** Temporarily pause the affected key and model.
- **Unsupported model requests:** Temporarily pause the affected model.

Where available, actual rate-limit information is collected from provider response headers.

## Efficiency and long-running tasks

MultiAgent keeps long tasks more resilient without pretending to increase provider quotas:

- Provider HTTP connections are pooled per worker thread, reducing repeated TLS and connection setup.
- Conversation checkpoints are written atomically with owner-only file permissions where supported.
- The user's task is checkpointed before the first provider request, and tool results are checkpointed during execution.
- Quota waits are interruptible; cancellation does not have to wait for a sleep interval to finish.
- File reads stop at the tool-output budget, and grep streams files while skipping files larger than 2 MB.
- The default tool-step budget is 60 steps (30 for research), and quota waits can last up to 90 seconds before the run is returned to the user. Both are configurable under `agent.max_steps`, `agent.research_steps`, and `agent.max_wait_seconds`.
- Use `/compact` to replace a long transcript with a task-focused summary when the retained context becomes large.

Provider-side request and token limits remain unchanged. MultiAgent improves how efficiently it uses available capacity; it does not circumvent provider restrictions.

## Install

MultiAgent requires Python 3.9 or newer.

### Linux, macOS and WSL

Extract the project and run:

```bash
cd MultiAgent
./add-to-path.sh
```

Open a new terminal and run:

```bash
multiagent
```

To open a specific project:

```bash
multiagent -w ~/project
```

To remove the PATH installation:

```bash
./add-to-path.sh remove
```

### Windows

1. Install Python from [python.org](https://www.python.org/).
2. Enable **Add python.exe to PATH**.
3. Double-click `add-to-path.cmd`.
4. Open a new terminal.
5. Run:

```powershell
multiagent
```

To open a specific project:

```powershell
multiagent -w C:\path\to\project
```

To remove the PATH installation:

```powershell
add-to-path.cmd remove
```

### Manual installation

Without the installation scripts:

```bash
cd MultiAgent  # the extracted repository directory
python3 -m pip install -r requirements.txt
python3 -m multiagent -w /path/to/project
```

This runs MultiAgent from the extracted source tree; installing `requirements.txt` installs dependencies, not a global `multiagent` command. Use the platform installation scripts above to add the command to your PATH.

To select a specific Python interpreter:

```bash
export MULTIAGENT_PYTHON=/path/to/python
```

## First run: Configure API keys

On the first launch, MultiAgent opens the Settings page on the API keys tab.

Select a provider, enter your API key and press **Add**.

Multiple keys can be added for the same provider.

| Provider | Environment variable | API access |
|---|---|---|
| Gemini | `GEMINI_API_KEY` | Google AI Studio |
| NVIDIA | `NVIDIA_API_KEY` | NVIDIA |
| Groq | `GROQ_API_KEY` | Groq |
| Cerebras | `CEREBRAS_API_KEY` | Cerebras |
| OpenRouter | `OPENROUTER_API_KEY` | OpenRouter |
| OpenCode | `OPENCODE_API_KEY` | OpenCode |
| Hugging Face | `HF_TOKEN` | Hugging Face |
| Mistral | `MISTRAL_API_KEY` | Mistral |

**Important:** A Gemini API key is required for the Gemini dispatcher. Without it, MultiAgent uses local routing rules instead.

API access and free-tier limits vary by provider and model. A free account does not necessarily provide unrestricted API access.

## Using MultiAgent

Start MultiAgent inside a project directory:

```bash
multiagent
```

Enter a task and press Enter.

Example:

```text
Add error handling and retry logic to the API client.
```

Attach files using:

```text
@file.py
```

Attach images using:

```text
@shot.png
```

The application supports several interaction modes:

| Mode | Purpose |
|---|---|
| `code` | File operations, commands, web and screen tools |
| `ask` | Read-only questions |
| `chat` | Conversation without tools |

File writes, shell commands, web access and screenshots require approval unless automatic approval is enabled.

### Keyboard shortcuts

| Shortcut | Action |
|---|---|
| F2 | Select model |
| F3 | Select thinking level |
| F4 | Select shell |
| F5 | Toggle auto-approve |
| F6 | Toggle wider monitor |
| F7 | Change mode |
| F8 | Voice input |
| F9 | Screenshot |
| F10 | Settings |
| Esc | Cancel |
| Ctrl + P | Command palette |
| Ctrl + T | Next tab |

### Commands

MultiAgent includes commands for managing conversations, models and development tasks.

| Command | Purpose |
|---|---|
| `/new` | Start a new conversation |
| `/resume` | Resume the previous conversation |
| `/session` | Manage conversations |
| `/model` | Select a model |
| `/models` | List available models |
| `/effort` | Set thinking level |
| `/dispatch` | Manage the dispatcher |
| `/providers` | Inspect providers and keys |
| `/limits` | Inspect quota limits |
| `/usage` | View usage information |
| `/settings` | Open settings |
| `/plan` | Create a task plan |
| `/go` | Execute a plan |
| `/research` | Research a topic |
| `/review` | Review code |
| `/fix` | Fix code |
| `/test` | Run testing workflows |
| `/undo` | Undo supported file edits |
| `/diff` | View file changes |
| `/help` | Show available commands |

Use `/help` inside the application for complete command documentation.

## Web dashboard

Launch the dashboard using:

```bash
multiagent --web
```

Or use:

```text
/web
```

The dashboard runs locally on `127.0.0.1` and provides a link containing a random access token.

It provides access to:

- Live model quota.
- API key status.
- Provider information.
- Model selection.
- Thinking level.
- Dispatcher settings.
- Colour schemes.
- Execution mode.
- Run cancellation.
- Key recovery.

The dashboard is designed for local access and requires the generated token for requests.

## Settings and configuration

Settings can be accessed using F10, Ctrl + O, `/settings` or the settings icon.

| Section | Purpose |
|---|---|
| Model | Dispatcher, briefs, auto-switch, thinking level, shell and colours |
| API keys | Add, replace, remove, reorder and disable keys |
| Security | Optional password protection for saved keys |

Settings are stored locally in:

```text
~/.config/multiagent/
```

On Windows:

```text
%USERPROFILE%\.config\multiagent\
```

The `MULTIAGENT_HOME` environment variable can override the default settings directory.

### Custom configuration

Generate a configuration file using:

```bash
multiagent --init-config
```

This creates `multiagent.json` in the current project directory.

Configuration supports:

- Provider definitions.
- Model identifiers.
- API endpoints.
- Request and token limits.
- Shared provider limits.
- Thinking-level capabilities.
- Model discovery.
- Custom headers.
- Dispatcher configuration.
- Agent model patterns.
- Web dashboard settings.

Keep API keys out of configuration files.

## Colour schemes

MultiAgent includes seven colour schemes:

- Midnight (default).
- Daylight.
- Nord.
- Dracula.
- Gruvbox.
- Solarized.
- Contrast.

Change the active scheme through Settings, the `/theme` command or the `--theme` option.

## Privacy and data

MultiAgent stores its configuration, conversations and project-related data locally.

Conversations are stored inside the project directory:

```text
.multiagent/
```

Add this entry to your project's `.gitignore` to avoid committing conversation data:

```gitignore
.multiagent/
```

API keys are stored in the local settings directory. Optional password protection encrypts saved keys, while environment-variable keys remain available without being stored as encrypted settings.

**Dispatcher privacy:** In automatic mode, Gemini receives your original task (up to 3,000 characters), recent conversation text (up to 1,500 characters), mode, image-attachment status and available model information. Attached file contents, screenshots, command output and tool results are not sent to the dispatcher.

The selected working model receives the information required to perform the task.

Use `/dispatch off` to disable Gemini dispatching.

> Treat API keys, conversation history and project data as sensitive. Optional password protection is not a replacement for full-disk encryption.

## Known limitations

- Real provider APIs have not been tested; routing and task flows were tested using simulated providers.
- Windows and macOS have not been tested.
- Provider model identifiers and quota limits may change.
- Token streaming is not supported; responses appear when complete.
- `/undo` only tracks edits made through the file tools.
- Voice input requires additional audio dependencies.
- Screenshot functionality requires supported system screenshot utilities or `mss`.
- Provider free-tier availability and restrictions are outside MultiAgent's control.

## Project files

| File / Directory | Purpose |
|---|---|
| `bin/multiagent` | Application launcher |
| `add-to-path.sh` | Unix installation script |
| `add-to-path.cmd` | Windows installation script |
| `requirements.txt` | Python dependencies |
| `multiagent/` | Application package |
| `multiagent.json` | Optional project configuration |
| `.multiagent/` | Project conversation data |
| `README.md` | Project documentation |

## Project status

MultiAgent is designed to provide a unified coding workflow across multiple API providers, with automatic model selection, quota-aware switching and shared conversation context.

Its provider integrations and platform compatibility should be validated against real environments before relying on them in production.

---

**MultiAgent — One task, multiple models, one continuous workflow.**

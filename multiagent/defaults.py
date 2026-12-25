"""Built-in provider setup used when you have no multiagent.json. API keys are NOT stored here: add them in
Settings (F10 -> API keys), or put them in environment variables named like GEMINI_API_KEY, GEMINI_API_KEY_2, ...

The model ids and limits are starting points, checked against each provider's docs in December 2026. Free tiers and
model names change often, so providers marked "discover" also ask the provider which models it offers right now
(Settings > Model > Refresh models, or /models refresh), and the app learns real limits from the provider's answers.
"plan" says what the provider's own docs promise today: free | trial | credits | app.
Run `multiagent --init-config` to write this to multiagent.json and edit it (limits, vision models, media tools...).
"""
DEFAULT_CONFIG = {
  "providers": {
    # Google AI Studio. The free quota belongs to the Google Cloud project, not the key, and resets at midnight Pacific.
    # Google no longer prints per-model free limits, so these are cautious placeholders; Gemini 2.5 models only
    # remain free for accounts that already used them.
    "gemini": {
      "type": "openai",
      "base_url": "https://generativelanguage.googleapis.com/v1beta/openai",
      "plan": "free",
      "note": "Google AI Studio free tier (per project; some models are paid-only)",
      "reset_tz": "America/Los_Angeles",
      "models": [
        "gemini-3.8-flash",
        "gemini-3.6-flash",
        "gemini-3.5-flash-lite",
        "gemini-3.1-flash-lite",
        "gemma-4-31b-it",
        "gemma-4-26b-a4b-it"
      ],
      "vision_models": ["gemini-*", "gemma-4*"],
      "efforts": {"gemini-*": ["low", "medium", "high"], "gemma-*": []},
      "limits": {
        "default": {"rpm": 10, "rpd": 250},
        "per_model": {
          "gemini-3.5-flash-lite": {"rpm": 15, "rpd": 1000},
          "gemini-3.1-flash-lite": {"rpm": 15, "rpd": 1000},
          "gemma-4-31b-it": {"rpm": 30, "rpd": 1000},
          "gemma-4-26b-a4b-it": {"rpm": 30, "rpd": 1000}
        }
      },
      "key_env_prefix": "GEMINI_API_KEY"
    },
    # NVIDIA build.nvidia.com hosted models: free for development, about 40 requests/minute for the whole account.
    "nvidia": {
      "type": "openai",
      "base_url": "https://integrate.api.nvidia.com/v1",
      "plan": "free",
      "note": "NVIDIA developer API (about 40 requests/minute per account, development use)",
      "models": [
        "moonshotai/kimi-k3.1-pro",
        "nvidia/nemotron-3-ultra-550b-a55b",
        "mistralai/mistral-large-4-1t-a52b",
        "z-ai/glm-5.3-flash",
        "minimaxai/minimax-m3.1-flash",
        "nvidia/nemotron-3.5-lightning-30b-a3b",
        "thinkingmachines/inkling-2-small",
        "stepfun-ai/step-5-preview",
        "nvidia/nemotron-3.5-super-vl-120b-a12b"
      ],
      "vision_models": ["nvidia/nemotron-3.5-super-vl-*", "nvidia/nemotron-3-nano-omni-*", "google/gemma-3-*"],
      "image_format": "openai",
      "efforts": {"openai/gpt-oss-*": ["low", "medium", "high"], "*": []},
      "discover": {"authoritative": True, "max": 12},
      "shared_limits": {"rpm": 40},
      "limits": {"default": {"concurrent": 4}},
      "key_env_prefix": "NVIDIA_API_KEY"
    },
    # Groq free plan. The table on console.groq.com/docs/rate-limits is per organization and per model.
    "groq": {
      "type": "openai",
      "base_url": "https://api.groq.com/openai/v1",
      "plan": "free",
      "note": "Groq free plan (small per-model limits)",
      "models": [
        "openai/gpt-oss-120b",
        "openai/gpt-oss-20b",
        "qwen/qwen3.8-27b"
      ],
      "discover": {"authoritative": True, "max": 10},
      "limits": {"default": {"rpm": 10, "rpd": 100, "tpm": 8000, "tpd": 200000}},
      "key_env_prefix": "GROQ_API_KEY"
    },
    # Cerebras: its rate-limit page (Dec 2026) describes a free TRIAL - $5 of credits for 30 days, and a verified
    # payment method is required. The limits below are the trial's.
    "cerebras": {
      "type": "openai",
      "base_url": "https://api.cerebras.ai/v1",
      "plan": "trial",
      "note": "Cerebras free trial ($5 credit for 30 days; a payment method must be verified)",
      "models": [
        "gpt-oss-120b",
        "qwen-3.8-27b",
        "inkling-2-small"
      ],
      "discover": {"authoritative": True, "max": 8},
      "limits": {
        "default": {"rpm": 10, "tpm": 60000},
        "per_model": {
          "gpt-oss-120b": {"rpm": 5, "tpm": 90000, "tpd": 1000000},
          "inkling-2-small": {"rpm": 15, "tpm": 150000, "tpd": 1000000},
          "qwen-3.8-27b": {"rpm": 300, "tpm": 750000}
        }
      },
      "key_env_prefix": "CEREBRAS_API_KEY"
    },
    # OpenRouter: the models whose id ends in ":free". 20 requests/minute and 50/day for ALL free models together
    # (1000/day once you have bought $10 of credit - raise "rpd" below if you have). Understands every thinking level.
    "openrouter": {
      "type": "openai",
      "base_url": "https://openrouter.ai/api/v1",
      "plan": "free",
      "note": "OpenRouter :free models (20 requests/minute, 50/day shared by all of them; 1000/day with $10 credit)",
      "models": [
        "meta/muse-ember-1.1:free",
        "recursive/flint-v1.1:free"
      ],
      "discover": {"free_only": True, "max": 20},
      "efforts": ["low", "medium", "high", "xhigh", "max"],
      "effort_param": "reasoning.effort",
      "shared_limits": {"rpm": 20, "rpd": 50},
      "limits": {"default": {"concurrent": 3}},
      "key_env_prefix": "OPENROUTER_API_KEY"
    },
    # OpenCode (opencode.ai/docs/zen). Its docs say: "Free-tier chat models require OpenCode; use paid models or Go
    # from other clients." So the free models below are expected to be refused when called from here - they are
    # listed because you asked for OpenCode; the router pauses a refused model and carries on with the others.
    # Paid models and the Go plan work from any client (base_url .../inference/go/openai/v1 for Go).
    "opencode": {
      "type": "openai",
      "base_url": "https://opencode.ai/inference/openai/v1",
      "plan": "app",
      "note": "OpenCode Zen: its free models only work inside the OpenCode app (per their docs)",
      "models": [
        "big-pickle",
        "deepseek-v4.1-flash-free",
        "mimo-v2.6-flash-free",
        "nemotron-3.5-lightning-free"
      ],
      "effort_param": None,
      "limits": {"default": {"concurrent": 2}},
      "key_env_prefix": "OPENCODE_API_KEY"
    },
    # Hugging Face Inference Providers (router). Its pricing page says free accounts get no monthly credit, so this
    # works with PRO credits or credits you bought. Model ids are Hugging Face repo ids.
    "huggingface": {
      "type": "openai",
      "base_url": "https://router.huggingface.co/v1",
      "plan": "credits",
      "note": "Hugging Face Inference Providers: free accounts have no credits - needs PRO or bought credits",
      "models": [
        "openai/gpt-oss-120b",
        "Qwen/Qwen3-Coder-480B-A35B-Instruct",
        "meta-llama/Llama-3.3-70B-Instruct"
      ],
      "limits": {"default": {"concurrent": 4}},
      "key_env_prefix": "HF_TOKEN"
    },
    # Mistral La Plateforme. Mistral's tier docs say API calls on the free plan fail with HTTP 402 until you add
    # credits, while its help centre still describes a free "Experiment" plan (verified phone number, no card).
    # The two disagree: try a key - a 402 parks it for six hours, anything else means it works.
    "mistral": {
      "type": "openai",
      "base_url": "https://api.mistral.ai/v1",
      "plan": "credits",
      "note": "Mistral La Plateforme: the docs say free-plan API calls fail with HTTP 402 until credits are added; the help centre still describes a free Experiment plan - try a key",
      "models": [
        "mistral-small-latest",
        "codestral-latest",
        "mistral-medium-latest"
      ],
      "effort_param": None,
      "limits": {"default": {"rpm": 30}},
      "key_env_prefix": "MISTRAL_API_KEY"
    }
  },
  # The dispatcher: Gemini reads each task and the models available right now, rewrites the task as a clear brief
  # and picks the model and thinking level. When that model hits its limit, Gemini is asked again. It uses the first
  # of "models" that has quota. Needs a Gemini key; without one (or when Gemini is limited) local rules choose.
  "dispatcher": {
    "enabled": True,
    "rewrite": True,
    "provider": "gemini",
    "models": ["gemini-3.5-flash-lite", "gemini-3.1-flash-lite", "gemini-3.6-flash"]
  },
  "agent": {
    "models": ["*"],
    "mode": "code",
    "effort": "auto",
    "shell": None,
    "max_steps": 60,
    "research_steps": 30,
    "max_tokens": 4096,
    "max_wait_seconds": 90,
    "context_chars": 300000
  },
  "media": {
    "stt": {
      "provider": "groq",
      "model": "whisper-large-v3-turbo",
      "language": "en"
    }
  },
  "search": {
    "engine": "ddg"
  },
  "web": {
    "port": 8765
  }
}
# Updated 2026-10-28

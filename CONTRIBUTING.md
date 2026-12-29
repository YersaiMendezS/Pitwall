# Contributing

Thank you for helping improve `pitwall`!

## Development Setup

```bash
uv sync
cp data/master_cv.example.yaml data/master_cv.yaml
cp pitwall.example.toml pitwall.toml
uv run pytest -q
```

## Adding a New Agent Preset

1. Add the preset definition to `AGENT_PRESETS` and `AUTO_DETECT_ORDER` in `src/pitwall/job_hunt.py` (include `command`, and optionally `resume_command` / `continue_command` for same-conversation continuity).
2. Add the preset literal to `AgentPreset` in `src/pitwall/config.py`.
3. Add the `<option>` entry to `#agentPresetSelect` in `src/pitwall/templates/dashboard.html`.
4. Add unit tests in `tests/test_job_hunt.py`.

## Pull Request Checklist

- Do not commit personal data (`data/master_cv.yaml`, `pitwall.toml`, `applications/`, `.env`).
- Keep subprocess calls `argv`-based (`shell=False`).
- Tests must pass against `data/master_cv.example.yaml` with `uv run pytest -q`.

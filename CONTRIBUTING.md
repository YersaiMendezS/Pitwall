# Contributing

Thank you for helping improve `cv-tailor`!

## Development Setup

```bash
uv sync
cp data/master_cv.example.yaml data/master_cv.yaml
cp cv-tailor.example.toml cv-tailor.toml
uv run pytest -q
```

## Adding a New Agent Preset

1. Add the preset definition to `AGENT_PRESETS` and `AUTO_DETECT_ORDER` in `src/cv_tailor/job_hunt.py` (include `command`, and optionally `resume_command` / `continue_command` for same-conversation continuity).
2. Add the preset literal to `AgentPreset` in `src/cv_tailor/config.py`.
3. Add the `<option>` entry to `#agentPresetSelect` in `src/cv_tailor/templates/dashboard.html`.
4. Add unit tests in `tests/test_job_hunt.py`.

## Pull Request Checklist

- Do not commit personal data (`data/master_cv.yaml`, `cv-tailor.toml`, `applications/`, `.env`).
- Keep subprocess calls `argv`-based (`shell=False`).
- Tests must pass against `data/master_cv.example.yaml` with `uv run pytest -q`.

# HYDRA implementation notes

- Treat `DESIGN.MD` as the product and architecture source of truth.
- Keep HYDRA independent from the neighboring `ARTEX/` repository.
- Keep secrets out of config, command-line arguments, logs, and source control. Credential access
  must fail closed if Windows Credential Manager is unavailable.
- Keep CLI handlers thin; put config and credential behavior in their own modules.
- Keep provider calls and tool execution behind interfaces added in later phases.
- Use a project-local virtual environment; prefer `uv`, or use `python -m venv` if `uv` is not
  installed. Do not install dependencies globally.
- Before completing a change, report which checks were run. Do not use live provider credentials
  for routine development checks.
- Maintain the root `CHANGELOG.md`: add one concise, dated entry per coding session with phase,
  changes, checks/results, and the next concrete item. Put the newest entry first.

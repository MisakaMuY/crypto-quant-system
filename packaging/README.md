# Windows application package

Install the optional build dependencies in an isolated development environment, then run PyInstaller with `packaging/windows.spec` from the repository root. Output is an onedir application with an embedded multi-resolution icon. Keep `_internal` beside the EXE.

The spec includes Git-tracked resources only and explicitly excludes `.env` and tests. Stage newly added source and baseline resources before building. Do not include local credentials or databases. Build-host OpenAI runtime native DLLs are excluded; Poppler ICU is incompatible with Windows ICU used by Qt.

`install.ps1` copies a new version into the user's Programs directory, preserving existing version folders. Supply ExistingWorkspace, EnvFile and DataStore explicitly. Settings/desktop.json stores paths only; original account files are not copied, cleared or migrated. Installation alone does not start trading or schedule tasks.

Validate the installed executable using `--verify-install REPORT.json`, then verify stdout from `-m data --help`, `-m validation_core --help` and `-m execution --help` with subprocess pipes. GUI and taskbar checks must use the actual EXE. Existing worker APIs retain their -m argument contracts; unsupported modules are rejected.

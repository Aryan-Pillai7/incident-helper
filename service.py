# Runs this project as a scheduled job with py-platform-kit: retries, a trace, health and failure alerts.
# Try it with: uv run --group service python service.py --once

import subprocess
import sys

from platform_kit import Service, ServiceSettings, SettingsError, get_logger, load

COMMAND = ["incident-helper", "replay"]
log = get_logger("incident-helper")


def build(settings: ServiceSettings) -> Service:
    service = Service(settings)

    @service.job(cron="0 6 * * *")
    def run_project():
        command = [sys.executable if COMMAND[0] == "python" else COMMAND[0], *COMMAND[1:]]
        done = subprocess.run(command, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=3600)
        for line in (done.stdout + done.stderr).splitlines()[-20:]:
            log.info(line)
        done.check_returncode()

    return service


if __name__ == "__main__":
    try:
        settings = load(ServiceSettings)
    except SettingsError as error:
        sys.exit(str(error))
    sys.exit(build(settings).main())

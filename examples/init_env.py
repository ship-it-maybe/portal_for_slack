"""Create a local Compose configuration without touching an existing .env."""

import os
import secrets
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def main() -> None:
    template = (ROOT / ".env.template").read_text(encoding="utf-8")
    for name in ("SECRET_KEY", "DB_PASSWORD", "REDIS_PASSWORD"):
        setting = f"\n{name}=\n"
        if template.count(setting) != 1:
            raise SystemExit(f"Expected one empty {name} in .env.template")
        template = template.replace(setting, f"\n{name}={secrets.token_urlsafe(48)}\n")

    try:
        fd = os.open(ROOT / ".env", os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:
        raise SystemExit(".env already exists. Kept your settings.") from None
    with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as env:
        env.write(template)
    print("Created .env. Start Portal with docker compose up --build -d admin")


if __name__ == "__main__":
    main()


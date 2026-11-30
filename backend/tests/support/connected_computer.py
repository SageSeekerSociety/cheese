"""A computer on the far end of the device hub, holding subscription logins.

Stands in for the hub (``is_online``, ``exec``, ``disconnect_device``) with a
single computer behind it, which runs what the platform asks of its connector
the way the connector does: `cheesehost claude logout <id>` logs that login
out there, `cheesehost link revoked` has it remove itself, and the platform's
login question (`owner_login.program`) is answered with the logins still
logged in. A test reads what the computer ended up as — online or not, which
logins it still holds, whether it removed itself — not what it was asked.
"""

import json
from typing import Any

from app.domain.agent import device_link


class ConnectedComputer:
    def __init__(self, device_id: str = "", *, online: bool = True) -> None:
        self.device_id = device_id
        self.online = online
        #: Logins logged in on the computer, by the id it knows them by.
        self.logged_in: set[str] = set()
        self.removed_itself = False
        #: False: the platform's Python cannot run there (its connector still
        #: updating), so the login question goes unanswered.
        self.answers = True

    def is_online(self, device_id: str) -> bool:
        return self.online and device_id == self.device_id

    async def disconnect_device(self, device_id: str) -> None:
        if device_id == self.device_id:
            self.online = False

    async def exec(self, device_id: str, argv: list[str], **_: Any) -> dict:
        if not self.is_online(device_id):
            raise ConnectionError(f"{device_id} is not connected")
        if argv[:3] == ["cheesehost", "claude", "logout"]:
            self.logged_in.discard(argv[3])
        elif argv[:3] == ["cheesehost", "link", "revoked"]:
            self.removed_itself = True
        elif argv[:1] == [device_link.PYTHON] and not self.answers:
            return {"exit": 1, "stdout": "", "stderr": "connector still updating"}
        elif argv[:1] == [device_link.PYTHON]:
            answer = {
                "installed": True,
                "logins": [
                    {
                        "id": login,
                        "status": {"loggedIn": True, "authMethod": "claude.ai"},
                    }
                    for login in sorted(self.logged_in)
                ],
            }
            return {"exit": 0, "stdout": json.dumps(answer), "stderr": ""}
        else:
            return {"exit": 1, "stdout": "", "stderr": f"unknown command {argv}"}
        return {"exit": 0, "stdout": "", "stderr": ""}

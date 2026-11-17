"""Open the workbench alone without starting the original UI observers or workers."""

import sys

from PySide6.QtWidgets import QApplication

from app.pages.okx_toolkit import ToolkitDialog
from exchange.okx import ENV_FILE
from execution.okx_account import credentials_path


def main() -> int:
    app = QApplication(sys.argv)
    dialog = ToolkitDialog(env_path=credentials_path(ENV_FILE))
    dialog.show()
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())

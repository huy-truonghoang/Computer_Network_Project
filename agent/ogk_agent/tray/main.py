import sys

from PyQt6.QtWidgets import QApplication
from PyQt6.QtGui import QFont

from dashboard import Dashboard


def main():
    app = QApplication(sys.argv)
    app.setApplicationName("OpenGuard Kids")
    app.setOrganizationName("OpenGuard Kids")
    app.setQuitOnLastWindowClosed(False)
    app.setFont(QFont("Segoe UI", 10))

    window = Dashboard()
    window.show()
    sys.exit(app.exec())


if __name__ == "__main__":
    main()

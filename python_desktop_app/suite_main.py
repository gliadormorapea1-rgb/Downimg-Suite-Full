"""Unified desktop entry point for Downimg Suite."""
from __future__ import annotations

import os
import sys
from pathlib import Path

from PySide6.QtGui import QFont
from PySide6.QtWidgets import QApplication, QMainWindow, QTabWidget

from gui.main_window import MainWindow as DownimgNextWindow
from mediaharvester.gui import MainWindow as MediaHarvesterWindow
from gui.theme import DARK_STYLESHEET


class SuiteWindow(QMainWindow):
    def __init__(self) -> None:
        super().__init__()
        self.setWindowTitle("Downimg Suite")
        self.resize(1380, 900)
        tabs = QTabWidget(self)
        tabs.setDocumentMode(True)
        tabs.setTabsClosable(False)
        self.downimg = DownimgNextWindow()
        self.mediaharvester = MediaHarvesterWindow()
        tabs.addTab(self.downimg, "DownimgNext")
        tabs.addTab(self.mediaharvester, "MediaHarvester")
        self.setCentralWidget(tabs)

    def closeEvent(self, event) -> None:
        # Give both embedded tools a chance to stop their workers safely.
        for child in (self.downimg, self.mediaharvester):
            if child.isVisible():
                child.close()
                if child.isVisible():
                    event.ignore()
                    return
        event.accept()


def main() -> int:
    if getattr(sys, "frozen", False):
        browser_dir = Path(sys.executable).resolve().parent / "playwright-browsers"
        if browser_dir.is_dir():
            os.environ["PLAYWRIGHT_BROWSERS_PATH"] = str(browser_dir)
    app = QApplication(sys.argv)
    app.setApplicationName("Downimg Suite")
    app.setOrganizationName("Downimg Suite")
    app.setFont(QFont("Segoe UI", 10))
    app.setStyleSheet(DARK_STYLESHEET)
    window = SuiteWindow()
    window.show()
    return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())

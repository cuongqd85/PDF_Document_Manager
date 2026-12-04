"""Qt stylesheet theme and Vietnamese Windows font helpers."""

from __future__ import annotations

from PySide6.QtGui import QFont
from PySide6.QtWidgets import QApplication


def apply_app_theme(app: QApplication, *, font_size_pt: int = 10) -> None:
    """Apply crisp corporate light QSS and Segoe UI Vietnamese font across the app."""
    font = QFont("Segoe UI", font_size_pt)
    app.setFont(font)

    qss = f"""
    QMainWindow, QDialog {{
        background-color: #F4F6F9;
        color: #1F2937;
        font-family: "Segoe UI", "Arial", sans-serif;
        font-size: {font_size_pt}pt;
    }}
    QFrame#TopHeader {{
        background-color: #1B3A5C;
        color: #FFFFFF;
        border-bottom: 1px solid #142C46;
    }}
    QLabel#AppTitle {{
        color: #FFFFFF;
        font-size: 13pt;
        font-weight: 700;
        letter-spacing: 0.4px;
    }}
    QLabel#HeaderStatus {{
        color: #D7E6F5;
        font-size: 9pt;
    }}
    QFrame#Sidebar {{
        background-color: #FFFFFF;
        border-right: 1px solid #D9E0E8;
    }}
    QPushButton[navItem="true"] {{
        text-align: left;
        padding: 10px 14px;
        border: none;
        border-radius: 6px;
        color: #334155;
        font-weight: 500;
        background-color: transparent;
        margin: 2px 8px;
    }}
    QPushButton[navItem="true"]:hover {{
        background-color: #EDF2F8;
        color: #0F2B46;
    }}
    QPushButton[navItem="true"]:checked {{
        background-color: #1B3A5C;
        color: #FFFFFF;
        font-weight: 600;
    }}
    QPushButton {{
        padding: 6px 12px;
        border: 1px solid #CBD5E1;
        border-radius: 5px;
        background-color: #FFFFFF;
        color: #1E293B;
    }}
    QPushButton:hover {{
        background-color: #F1F5F9;
        border-color: #94A3B8;
    }}
    QPushButton[primary="true"] {{
        background-color: #1B5E9E;
        color: #FFFFFF;
        border: 1px solid #164C80;
        font-weight: 600;
    }}
    QPushButton[primary="true"]:hover {{
        background-color: #164C80;
    }}
    QPushButton[danger="true"] {{
        background-color: #DC2626;
        color: #FFFFFF;
        border: 1px solid #B91C1C;
    }}
    QLineEdit, QComboBox, QSpinBox, QDateEdit, QTextEdit, QPlainTextEdit {{
        background-color: #FFFFFF;
        border: 1px solid #CBD5E1;
        border-radius: 4px;
        padding: 4px 6px;
        color: #1E293B;
    }}
    QLineEdit:focus, QComboBox:focus, QTextEdit:focus, QPlainTextEdit:focus {{
        border-color: #1B5E9E;
    }}
    QTableView, QTableWidget {{
        background-color: #FFFFFF;
        alternate-background-color: #F8FAFC;
        gridline-color: #E2E8F0;
        border: 1px solid #D9E0E8;
        selection-background-color: #DCEAFB;
        selection-color: #0F172A;
    }}
    QHeaderView::section {{
        background-color: #EEF2F6;
        color: #1E293B;
        font-weight: 600;
        padding: 6px 8px;
        border: none;
        border-right: 1px solid #D9E0E8;
        border-bottom: 1px solid #CBD5E1;
    }}
    QGroupBox {{
        font-weight: 600;
        border: 1px solid #D9E0E8;
        border-radius: 6px;
        margin-top: 10px;
        padding-top: 10px;
        background-color: #FFFFFF;
    }}
    QGroupBox::title {{
        subcontrol-origin: margin;
        left: 10px;
        padding: 0 4px;
        color: #1B3A5C;
    }}
    QTabWidget::pane {{
        border: 1px solid #D9E0E8;
        background-color: #FFFFFF;
        border-radius: 4px;
    }}
    QTabBar::tab {{
        background: #E8EDF3;
        padding: 7px 14px;
        margin-right: 2px;
        border-top-left-radius: 4px;
        border-top-right-radius: 4px;
    }}
    QTabBar::tab:selected {{
        background: #FFFFFF;
        font-weight: 600;
        color: #1B3A5C;
    }}
    QStatusBar {{
        background-color: #E8EEF5;
        color: #1E293B;
        border-top: 1px solid #CBD5E1;
    }}
    """
    app.setStyleSheet(qss)

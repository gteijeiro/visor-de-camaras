"""Shared dark theme for the desktop viewer. Native input and tab semantics stay intact."""

STYLE = """
QWidget { background-color:#101b23; color:#e6eef0; font-size:14px; }
QMainWindow, QStatusBar {background:#101b23;}
QLabel {background:transparent;}
QLabel#brand {font-size:22px; font-weight:750; color:#f3faf8;}
QLabel#brandMark {background:#24584c; border-radius:8px;}
QLabel#heading {font-size:20px; font-weight:650; color:#f2f7f7;}
QLabel#welcome {font-size:27px; font-weight:650; color:#eff9f6;}
QLabel#secondary, QLabel#tileMeta, QLabel#hint {color:#b5c6ce;}
QLabel#hint {padding-bottom:10px;}
QLabel#tileTitle {font-size:16px; font-weight:650;}
QFrame#tile {background:#192a35; border:1px solid #344650; border-radius:8px;}
QFrame#tile > QWidget {background:transparent;}
QFrame#tile[focusedCamera="true"] {border-color:#66aaa0;}
QPushButton, QToolButton, QComboBox, QLineEdit, QSpinBox, QDateTimeEdit {
  background:#20323e; color:#e6f1f0; border:1px solid #435966; border-radius:6px; padding:5px 8px;
}
QComboBox {padding-right:20px;}
QPushButton:hover, QToolButton:hover, QComboBox:hover {background:#2a414b; border-color:#73958f;}
QToolButton#iconAction {background:transparent; border:1px solid transparent; border-radius:6px; padding:2px 6px;}
QToolButton#iconAction:hover {background:#29414a; border-color:#47626c;}
QToolButton#iconAction:pressed, QToolButton#iconAction:checked {background:#234c44; border-color:#69ac9a;}
QToolButton#iconAction[primary="true"] {background:#275b4e; border-color:#528d7a; color:#f1fbf6; font-weight:600;}
QToolButton#iconAction[primary="true"]:hover {background:#306b5b;}
QToolButton#iconAction[compact="true"] {padding:0px 3px; font-size:12px;}
QToolButton::menu-indicator {image:none;}
QPushButton:disabled, QToolButton:disabled, QComboBox:disabled {color:#8fa1ab;}
QPushButton:focus, QToolButton:focus, QToolButton#iconAction:focus, QComboBox:focus, QLineEdit:focus, QDateTimeEdit:focus, QSpinBox:focus, QSlider:focus, QListWidget:focus, QTabBar:focus {
  border:2px solid #8be3c8;
}
QTabWidget::pane {border:0;}
QTabBar::tab {background:#17262f; color:#bdcbd0; padding:7px 13px; border-bottom:2px solid transparent;}
QTabBar::tab:selected {color:#b1f5de; background:#213a3a; border-bottom-color:#76dbb8;}
QTabBar#mainTabs::tab {padding:9px 16px; margin:3px 2px; border-radius:6px; font-weight:600;}
QTabBar#mainTabs::tab:!selected {background:transparent;}
QTabBar#mainTabs::tab:hover {background:#21333d;}
QListWidget, QTableWidget {background:#14232d; border:1px solid #344750; border-radius:7px; padding:4px; alternate-background-color:#192c36; selection-background-color:#2d514a; selection-color:white;}
QListWidget::item {padding:6px;}
QListWidget::item:selected {background:#2a5148; color:#f2fbf7;}
QListWidget#cameraList {background:#101c24; padding:3px;}
QMenu {background:#1c2f39; color:#e6f1ef; border:1px solid #486069; padding:4px;}
QMenu::item {padding:6px 21px 6px 8px; border-radius:4px;}
QMenu::item:selected {background:#2c564b; color:#ffffff;}
QMenu::item:disabled {color:#8fa1ab;}
QMenu::separator {height:1px; margin:4px; background:#40545c;}
QToolTip {background:#263d45; color:white; border:1px solid #668783; padding:4px;}
QStatusBar {color:#adc1c8;}
QWidget#monitorBar {background:#101b23;}
QLabel#monitorCaption {color:#d3e3e4; font-weight:600;}
"""

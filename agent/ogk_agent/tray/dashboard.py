from __future__ import annotations

from typing import Any

from PyQt6.QtCore import Qt, QThread, QTimer, pyqtSignal
from PyQt6.QtGui import QColor, QFont, QIcon, QPainter, QPen, QPixmap
from PyQt6.QtWidgets import (
    QApplication,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMainWindow,
    QMenu,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QSystemTrayIcon,
    QVBoxLayout,
    QWidget,
)

from api_client import fetch_state, send_time_extension


COLORS = {
    "background": "#F4F8FF",
    "white": "#FFFFFF",
    "blue": "#347FF0",
    "blue_dark": "#23345F",
    "blue_soft": "#E5EFFF",
    "text": "#26365F",
    "muted": "#7D8DB5",
    "green": "#2DBB87",
    "green_soft": "#E6F8F1",
    "border": "#E3EAF8",
    "orange": "#F5B84B",
}


def make_tray_icon() -> QIcon:
    pixmap = QPixmap(64, 64)
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.setBrush(QColor(COLORS["blue"]))
    painter.setPen(Qt.PenStyle.NoPen)
    painter.drawRoundedRect(5, 5, 54, 54, 18, 18)
    painter.setPen(QPen(QColor("white"), 4, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
    painter.drawArc(18, 15, 28, 28, 30 * 16, 300 * 16)
    painter.drawLine(32, 29, 32, 18)
    painter.drawLine(32, 29, 41, 34)
    painter.end()
    return QIcon(pixmap)


class Worker(QThread):
    finished_data = pyqtSignal(object, object)

    def __init__(self, task, *args):
        super().__init__()
        self.task = task
        self.args = args

    def run(self):
        try:
            result = self.task(*self.args)
            self.finished_data.emit(result, None)
        except Exception as exc:
            self.finished_data.emit(None, str(exc))


def card_frame() -> QFrame:
    frame = QFrame()
    frame.setObjectName("card")
    frame.setFrameShape(QFrame.Shape.NoFrame)
    return frame


def title_label(text: str, size: int = 13, color: str | None = None, bold: bool = True) -> QLabel:
    label = QLabel(text)
    label.setFont(QFont("Segoe UI", size, QFont.Weight.Bold if bold else QFont.Weight.Normal))
    label.setStyleSheet(f"color: {color or COLORS['muted']}; background: transparent;")
    return label


def format_minutes(minutes: int) -> str:
    minutes = max(0, int(minutes))
    hours, mins = divmod(minutes, 60)
    if hours:
        return f"{hours} giờ {mins} phút"
    return f"{mins} phút"


def first_int(data: dict, *keys: str, default: int = 0) -> int:
    for key in keys:
        value = data.get(key)
        if isinstance(value, (int, float)):
            return max(0, int(value))
    return default


class RequestDialog(QDialog):
    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("Xin thêm thời gian")
        self.setModal(True)
        self.setMinimumWidth(410)
        self.setStyleSheet(
            f"""
            QDialog {{
                background: {COLORS['white']};
                color: {COLORS['text']};
            }}
            QComboBox {{
                background: {COLORS['white']};
                color: {COLORS['text']};
                border: 1px solid #CBD5E1;
                border-radius: 9px;
                padding: 8px 10px;
            }}
            QComboBox QAbstractItemView {{
                background: {COLORS['white']};
                color: {COLORS['text']};
                selection-background-color: {COLORS['blue_soft']};
                selection-color: {COLORS['blue_dark']};
                border: 1px solid #CBD5E1;
            }}
            QLineEdit {{
                background: {COLORS['white']};
                color: {COLORS['text']};
                border: 1px solid #CBD5E1;
                border-radius: 9px;
                padding: 8px 10px;
            }}
            QPushButton {{
                background: {COLORS['blue']};
                color: white;
                border: none;
                border-radius: 8px;
                padding: 8px 14px;
                font-weight: 600;
            }}
            QPushButton:hover {{
                background: #2469D4;
            }}
            """
        )

        layout = QVBoxLayout(self)
        layout.setContentsMargins(18, 18, 18, 18)
        layout.setSpacing(12)
        layout.addWidget(title_label("Con muốn xin thêm bao lâu?", 17, COLORS["text"]))

        self.minutes = QComboBox()
        self.minutes.addItems(["15 phút", "30 phút", "45 phút"])
        self.minutes.setCurrentIndex(0)

        self.note = QLineEdit()
        self.note.setPlaceholderText("Lời nhắn gửi Ba/Mẹ (không bắt buộc)")

        layout.addWidget(title_label("Thời gian muốn xin", 10))
        layout.addWidget(self.minutes)
        layout.addWidget(title_label("Lời nhắn", 10))
        layout.addWidget(self.note)

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Cancel | QDialogButtonBox.StandardButton.Ok
        )
        buttons.button(QDialogButtonBox.StandardButton.Ok).setText("Gửi yêu cầu")
        buttons.button(QDialogButtonBox.StandardButton.Cancel).setText("Để sau")
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def values(self):
        return (15, 30, 45)[self.minutes.currentIndex()], self.note.text().strip()


class Dashboard(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle("OpenGuard Kids")
        self.setMinimumSize(820, 720)
        self.resize(1080, 840)

        self.state: dict[str, Any] = {}
        self.remaining_seconds = 0
        self.last_sync = None
        self.worker = None
        self.busy = False

        self._build_ui()
        self._build_tray()

        self.poll_timer = QTimer(self)
        self.poll_timer.timeout.connect(self.refresh_state)
        self.poll_timer.start(5000)

        self.clock_timer = QTimer(self)
        self.clock_timer.timeout.connect(self.tick_countdown)
        self.clock_timer.start(1000)

        self.refresh_state()

    def _build_ui(self):
        root = QWidget()
        root.setObjectName("root")
        self.setCentralWidget(root)
        page = QVBoxLayout(root)
        page.setContentsMargins(28, 22, 28, 22)
        page.setSpacing(16)

        # Header
        header = QHBoxLayout()
        brand = QHBoxLayout()
        logo = QLabel("🛡️")
        logo.setFont(QFont("Segoe UI Emoji", 30))
        brand.addWidget(logo)
        brand_text = QVBoxLayout()
        brand_text.addWidget(title_label("OpenGuard Kids", 22, "#31569A"))
        brand_text.addWidget(
            title_label("An toàn hôm nay, tự do khám phá ngày mai", 10, COLORS["muted"], False)
        )
        brand.addLayout(brand_text)
        header.addLayout(brand)
        header.addStretch(1)

        self.status_pill = QLabel("●  Đang kết nối...")
        self.status_pill.setObjectName("statusPill")
        self.status_pill.setAlignment(Qt.AlignmentFlag.AlignCenter)
        header.addWidget(self.status_pill)
        page.addLayout(header)

        # Main hero
        hero = QFrame()
        hero.setObjectName("hero")
        hero_layout = QHBoxLayout(hero)
        hero_layout.setContentsMargins(26, 24, 26, 24)
        hero_layout.setSpacing(24)

        mascot = QLabel("😊")
        mascot.setAlignment(Qt.AlignmentFlag.AlignCenter)
        mascot.setFont(QFont("Segoe UI Emoji", 72))
        mascot.setMinimumWidth(150)
        hero_layout.addWidget(mascot, 0)

        timer_box = QVBoxLayout()
        timer_box.setSpacing(12)
        timer_box.addWidget(title_label("◷  Thời gian còn lại hôm nay", 17, "#7485B0"))

        self.timer_label = QLabel("--:--:--")
        self.timer_label.setObjectName("timer")
        self.timer_label.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        self.timer_label.setMinimumWidth(240)
        timer_box.addWidget(self.timer_label)

        self.progress = QProgressBar()
        self.progress.setTextVisible(False)
        self.progress.setRange(0, 100)
        self.progress.setValue(0)
        self.progress.setFixedHeight(13)
        timer_box.addWidget(self.progress)

        self.request_button = QPushButton("⌛   Yêu cầu thêm thời gian")
        self.request_button.setObjectName("primaryButton")
        self.request_button.setMinimumHeight(58)
        self.request_button.clicked.connect(self.open_request_dialog)
        timer_box.addWidget(self.request_button)
        hero_layout.addLayout(timer_box, 1)
        page.addWidget(hero)

        # Summary cards
        cards = QGridLayout()
        cards.setSpacing(14)
        self.used_value = title_label("Đang tải...", 20, COLORS["text"])
        self.remaining_value = title_label("Đang tải...", 20, COLORS["text"])
        self.limit_value = title_label("Đang tải...", 20, COLORS["text"])
        self._add_stat_card(cards, 0, "📅", "Đã sử dụng hôm nay", self.used_value, COLORS["blue"])
        self._add_stat_card(cards, 1, "🕒", "Thời gian còn lại", self.remaining_value, COLORS["green"])
        self._add_stat_card(cards, 2, "🛡️", "Quy định hiện tại", self.limit_value, COLORS["blue"])
        page.addLayout(cards)

        # Status / latest request / block information
        info = QHBoxLayout()
        info.setSpacing(14)

        self.block_card = card_frame()
        block_layout = QVBoxLayout(self.block_card)
        block_layout.addWidget(title_label("Thông báo gần nhất", 13, COLORS["text"]))
        self.block_label = QLabel("Chưa có thông báo.")
        self.block_label.setWordWrap(True)
        self.block_label.setStyleSheet(f"color:{COLORS['muted']}; background:transparent;")
        block_layout.addWidget(self.block_label)
        info.addWidget(self.block_card, 1)

        self.request_card = card_frame()
        req_layout = QVBoxLayout(self.request_card)
        req_layout.addWidget(title_label("Yêu cầu của con", 13, COLORS["text"]))
        self.request_label = QLabel("Chưa có yêu cầu nào.")
        self.request_label.setWordWrap(True)
        self.request_label.setStyleSheet(f"color:{COLORS['muted']}; background:transparent;")
        req_layout.addWidget(self.request_label)
        info.addWidget(self.request_card, 1)
        page.addLayout(info)

        footer = QLabel("♥  Cố gắng sử dụng thời gian hợp lý nhé!")
        footer.setAlignment(Qt.AlignmentFlag.AlignCenter)
        footer.setStyleSheet("color:#7D9FE0; font-size:14px; padding:8px; background:transparent;")
        page.addWidget(footer)

        self.feedback = QLabel("Đang khởi động...")
        self.feedback.setWordWrap(True)
        self.feedback.setStyleSheet(f"color:{COLORS['muted']}; background:transparent;")
        page.addWidget(self.feedback)

        self.setStyleSheet(
            f"""
            QWidget#root {{ background:{COLORS['background']}; }}
            QFrame#hero {{
                background:qlineargradient(x1:0,y1:0,x2:1,y2:1,
                    stop:0 #E6F0FF, stop:1 #CFE2FF);
                border-radius:24px;
            }}
            QFrame#card {{
                background:{COLORS['white']};
                border:1px solid {COLORS['border']};
                border-radius:18px;
            }}
            QLabel#timer {{
                color:{COLORS['blue_dark']};
                font-family:'Segoe UI';
                font-size:40px;
                font-weight:800;
                background:transparent;
            }}
            QLabel#statusPill {{
                color:#168B63;
                background:{COLORS['green_soft']};
                border:1px solid #C9F0E2;
                border-radius:18px;
                padding:9px 16px;
                font-weight:600;
            }}
            QPushButton#primaryButton {{
                color:white;
                background:{COLORS['blue']};
                border:0;
                border-radius:20px;
                padding:12px 18px;
                font-size:16px;
                font-weight:700;
            }}
            QPushButton#primaryButton:hover {{ background:#2469D4; }}
            QPushButton#primaryButton:disabled {{ background:#9CB8E8; }}
            QProgressBar {{
                background:#D7E3F8;
                border:0;
                border-radius:6px;
            }}
            QProgressBar::chunk {{
                background:{COLORS['blue']};
                border-radius:6px;
            }}
            QComboBox, QLineEdit {{
                background:white;
                border:1px solid {COLORS['border']};
                border-radius:9px;
                padding:9px;
                color:{COLORS['text']};
            }}
            """
        )

    def _add_stat_card(self, grid, column, emoji, heading, value_label, accent):
        frame = card_frame()
        layout = QVBoxLayout(frame)
        layout.setContentsMargins(18, 16, 18, 16)
        top = QHBoxLayout()
        icon = QLabel(emoji)
        icon.setFont(QFont("Segoe UI Emoji", 25))
        top.addWidget(icon)
        top.addWidget(title_label(heading, 11, COLORS["muted"]))
        top.addStretch(1)
        layout.addLayout(top)
        layout.addWidget(value_label)
        grid.addWidget(frame, 0, column)

    def _build_tray(self):
        self.tray = QSystemTrayIcon(make_tray_icon(), self)
        self.tray.setToolTip("OpenGuard Kids")
        menu = QMenu()
        show_action = menu.addAction("Mở OpenGuard Kids")
        show_action.triggered.connect(self.show_dashboard)
        refresh_action = menu.addAction("Làm mới trạng thái")
        refresh_action.triggered.connect(self.refresh_state)
        menu.addSeparator()
        quit_action = menu.addAction("Thoát")
        quit_action.triggered.connect(QApplication.quit)
        self.tray.setContextMenu(menu)
        self.tray.activated.connect(self._tray_activated)
        self.tray.show()

    def _tray_activated(self, reason):
        if reason == QSystemTrayIcon.ActivationReason.Trigger:
            self.show_dashboard()

    def show_dashboard(self):
        self.show()
        self.showNormal()
        self.raise_()
        self.activateWindow()

    def closeEvent(self, event):
        if self.tray.isVisible():
            event.ignore()
            self.hide()
            self.tray.showMessage(
                "OpenGuard Kids",
                "Ứng dụng vẫn chạy ở khay hệ thống. Chọn biểu tượng để mở lại.",
                QSystemTrayIcon.MessageIcon.Information,
                2500,
            )
        else:
            event.accept()

    def refresh_state(self):
        if self.busy:
            return
        self.busy = True
        self.feedback.setText("Đang cập nhật trạng thái...")
        self.worker = Worker(fetch_state)
        self.worker.finished_data.connect(self._on_state_received)
        self.worker.start()

    def _on_state_received(self, data, error):
        self.busy = False
        if error:
            self.status_pill.setText("●  Chưa kết nối")
            self.status_pill.setStyleSheet(
                "color:#B45309;background:#FFF5DF;border:1px solid #F5E3B7;"
                "border-radius:18px;padding:9px 16px;font-weight:600;"
            )
            self.feedback.setText(error)
            return

        self.state = data or {}
        remaining = first_int(self.state, "remaining_min")
        quota = first_int(self.state, "daily_quota_min")
        bonus = first_int(self.state, "bonus_min")
        total_quota = quota + bonus

        if "remaining_min" not in self.state:
            remaining = max(0, total_quota)

        used = (
            max(0, total_quota - remaining)
            if total_quota
            else first_int(self.state, "used_min", "used_today_min", "usage_min")
        )

        self.remaining_seconds = remaining * 60
        self._render_timer()
        self.used_value.setText(format_minutes(used))
        self.remaining_value.setText(format_minutes(remaining))
        self.limit_value.setText(format_minutes(total_quota) if total_quota else "Chưa thiết lập")

        if total_quota > 0:
            self.progress.setValue(max(0, min(100, round(remaining / total_quota * 100))))
        else:
            self.progress.setValue(0)

        connected = bool(self.state.get("connected", False)) or total_quota > 0
        version = self.state.get("policy_version", 1)
        if connected:
            self.status_pill.setText(f"●  Đang hoạt động  ·  Luật v{version}")
            self.status_pill.setStyleSheet(
                "color:#168B63;background:#E6F8F1;border:1px solid #C9F0E2;"
                "border-radius:18px;padding:9px 16px;font-weight:600;"
            )
        else:
            self.status_pill.setText("●  Chờ kết nối Agent")
            self.status_pill.setStyleSheet(
                "color:#9A6B16;background:#FFF5DF;border:1px solid #F5E3B7;"
                "border-radius:18px;padding:9px 16px;font-weight:600;"
            )

        self._render_block()
        self._render_requests()
        self.feedback.setText("Đã đồng bộ với máy chủ cục bộ.")
        self.request_button.setEnabled(True)

    def _render_timer(self):
        seconds = max(0, self.remaining_seconds)
        hours, rem = divmod(seconds, 3600)
        minutes, secs = divmod(rem, 60)
        self.timer_label.setText(f"{hours:02d}:{minutes:02d}:{secs:02d}")

    def tick_countdown(self):
        if self.remaining_seconds > 0:
            self.remaining_seconds -= 1
            self._render_timer()

    def _render_block(self):
        block = self.state.get("last_block")
        if not isinstance(block, dict):
            self.block_label.setText("Chưa có thông báo chặn hoặc hết giờ nào.")
            return
        self.block_label.setText(
            f"Lý do: {block.get('reason', 'Chưa có')}\n"
            f"Ai đặt luật: {block.get('set_by', 'Phụ huynh')}\n"
            f"Mục: {block.get('subject', '-')}"
        )

    def _render_requests(self):
        requests = self.state.get("requests", [])
        if not requests:
            self.request_label.setText("Chưa có yêu cầu nào.")
            return
        latest = requests[-1]
        kind = "Xin thêm thời gian" if latest.get("kind") == "time_extension" else "Báo chặn nhầm"
        status_map = {
            "pending": "Đang chờ Ba/Mẹ phản hồi",
            "approved": "Đã được chấp thuận",
            "rejected": "Chưa được chấp thuận",
        }
        status = status_map.get(latest.get("status"), latest.get("status", "Chưa rõ"))
        reply = latest.get("parent_reply") or "Chưa có lời nhắn"
        self.request_label.setText(
            f"{kind} · {latest.get('minutes', 0)} phút\n"
            f"Trạng thái: {status}\n"
            f"Phản hồi: {reply}"
        )

    def open_request_dialog(self):
        dialog = RequestDialog(self)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        minutes, note = dialog.values()
        self.request_button.setEnabled(False)
        self.feedback.setText("Đang gửi yêu cầu tới Ba/Mẹ...")
        self.worker = Worker(send_time_extension, minutes, note)
        self.worker.finished_data.connect(self._on_request_sent)
        self.worker.start()

    def _on_request_sent(self, _result, error):
        self.request_button.setEnabled(True)
        if error:
            QMessageBox.warning(self, "Chưa gửi được yêu cầu", error)
            self.feedback.setText("Yêu cầu chưa được gửi. Con có thể thử lại.")
            return
        self.feedback.setText("Đã gửi yêu cầu. Hãy chờ Ba/Mẹ phản hồi nhé!")
        self.refresh_state()
# -*- coding: utf-8 -*-
"""群聊视频的独立原生播放窗口（PySide6 / QtMultimedia）。

背景：QtWebEngine 官方构建未启用 H.264/AAC 专有编解码，`<video>` 加载
`file://` 缓存的 mp4 会报 DEMUXER_ERROR_NO_SUPPORTED_STREAMS。QtMultimedia
的 FFmpeg 后端实测可解码同一文件，因此播放链路不再经过 Chromium。

安全契约：
  · 只读取 media_kinds.cached_path 校验过的 data/media 缓存文件；
  · 用 QFile 顺序设备 setSourceDevice，不用 file:// URL（空格路径会解析失败）；
  · 不联网、不传凭据、不修改缓存内容，窗口关闭即停止播放并释放设备。
"""
from __future__ import annotations

import media_kinds
from PySide6.QtCore import QFile, QIODevice, Qt
from PySide6.QtMultimedia import QAudioOutput, QMediaPlayer
from PySide6.QtMultimediaWidgets import QVideoWidget
from PySide6.QtWidgets import (QHBoxLayout, QLabel, QPushButton, QSlider,
                              QVBoxLayout, QWidget)


class VideoWindow(QWidget):
    """可独立移动/缩放的播放器；同一时刻只播放一个视频。"""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setWindowTitle("视频播放")
        self.resize(900, 640)
        self.setMinimumSize(560, 380)
        self._source: QFile | None = None
        self._path = None
        self._seeking = False
        self._closing = False

        self.player = QMediaPlayer(self)
        self.audio = QAudioOutput(self)
        self.player.setAudioOutput(self.audio)
        self.audio.setVolume(0.8)
        self.canvas = QVideoWidget(self)
        self.canvas.setMinimumSize(480, 270)
        self.player.setVideoOutput(self.canvas)

        self.toggle = QPushButton("暂停")
        self.toggle.setFixedWidth(76)
        self.slider = QSlider(Qt.Orientation.Horizontal)
        self.slider.setRange(0, 0)
        self.clock = QLabel("00:00 / 00:00")
        self.clock.setFixedWidth(104)
        self.system_btn = QPushButton("用系统播放器打开")
        self.system_btn.setToolTip("内置解码器不支持该格式时，交系统默认程序播放")
        self.note = QLabel("")

        bar = QHBoxLayout()
        bar.addWidget(self.toggle)
        bar.addWidget(self.slider, 1)
        bar.addWidget(self.clock)
        bar.addWidget(self.system_btn)
        info = QHBoxLayout()
        info.addWidget(self.note, 1)
        layout = QVBoxLayout(self)
        layout.addWidget(self.canvas, 1)
        layout.addLayout(bar)
        layout.addLayout(info)

        self.toggle.clicked.connect(self.toggle_play)
        self.system_btn.clicked.connect(self.open_external)
        self.slider.sliderPressed.connect(lambda: setattr(self, "_seeking", True))
        self.slider.sliderReleased.connect(self._seek)
        self.player.positionChanged.connect(self._on_position)
        self.player.durationChanged.connect(self._on_duration)
        self.player.playbackStateChanged.connect(self._on_state)
        self.player.errorOccurred.connect(self._on_error)
        self.player.mediaStatusChanged.connect(self._on_status)

    # ---- 控制 --------------------------------------------------------
    @staticmethod
    def _fmt(ms: int) -> str:
        sec = max(0, int(ms or 0)) // 1000
        return f"{sec // 60:02d}:{sec % 60:02d}"

    def _on_duration(self, ms):
        self.slider.setRange(0, max(0, int(ms or 0)))
        self._on_position(self.player.position())

    def _on_position(self, ms):
        if not self._seeking:
            self.slider.setValue(int(ms or 0))
        self.clock.setText(f"{self._fmt(ms)} / {self._fmt(self.player.duration())}")

    def _seek(self):
        self._seeking = False
        self.player.setPosition(self.slider.value())

    def _on_state(self, state):
        playing = state == QMediaPlayer.PlaybackState.PlayingState
        self.toggle.setText("暂停" if playing else "播放")

    def _on_status(self, status):
        if status == QMediaPlayer.MediaStatus.EndOfMedia:
            self.toggle.setText("重播")
            self.note.setText("播放结束")

    def _on_error(self, _error, message):
        self.note.setText("内置播放器无法解码：" + str(message or "未知错误")
                          + "，可点击「用系统播放器打开」")

    def toggle_play(self):
        if self._closing:
            return
        state = self.player.playbackState()
        if state == QMediaPlayer.PlaybackState.PlayingState:
            self.player.pause()
        else:
            if (self.player.mediaStatus() == QMediaPlayer.MediaStatus.EndOfMedia
                    or self.player.position() >= max(1, self.player.duration())):
                self.player.setPosition(0)
            self.player.play()

    def open_external(self):
        if self._path is None:
            return
        try:
            import win_windows
            win_windows.open_default(str(self._path))
            self.note.setText("已交系统默认播放器打开：" + self._path.name)
        except Exception as e:  # noqa: BLE001
            self.note.setText("打开系统播放器失败：" + str(e))

    # ---- 载入 --------------------------------------------------------
    def open_key(self, key) -> bool:
        """按缓存文件名打开视频；返回 False 时前端降级到系统播放器。"""
        path = media_kinds.cached_path(str(key or ""))
        if path is None or self._closing:
            return False
        self.player.stop()
        if self._source is not None:
            self._source.close()
            self._source = None
        source = QFile(str(path).replace("\\", "/"))
        if not source.open(QIODevice.OpenModeFlag.ReadOnly):
            self.note.setText("缓存文件不可读：" + path.name)
            return False
        self._source = source
        self._path = path
        self.player.setSourceDevice(source)
        self.setWindowTitle("视频播放 · " + path.name)
        self.note.setText("正在播放本地缓存：" + path.name)
        self.slider.setRange(0, 0)
        self.player.play()
        self.show()
        self.raise_()
        self.activateWindow()
        return True

    def keyPressEvent(self, event):
        if event.key() == Qt.Key.Key_Escape:
            self.close()
            return
        if event.key() == Qt.Key.Key_Space:
            self.toggle_play()
            return
        super().keyPressEvent(event)

    def closeEvent(self, event):
        self._closing = True
        self.player.stop()
        if self._source is not None:
            self._source.close()
            self._source = None
        super().closeEvent(event)


def attach_player(view, api) -> VideoWindow:
    """首次点击视频时才创建窗口，避免拖慢主窗口冷启动。"""
    win = getattr(view, "video_window", None)
    if win is None:
        win = VideoWindow()
        view.video_window = win
    api.video_handler = win.open_key
    return win

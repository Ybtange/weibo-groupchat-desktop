# -*- coding: utf-8 -*-
"""P7 验收探针：图片/GIF 自动缩略图、视频预览与播放入口、文件卡片与下载按钮。

用法：python p7_probe.py
结果：data/p7_probe_result.json，截图 data/_p7_media.png
说明：诊断模式下默认禁用自动加载以保证探针稳定；本探针显式放行一次，
      并把会话计数预置到 22（上限 24），最多补 2 张缩略图，避免吃掉预算。
"""
from __future__ import annotations

import json
import pathlib
import subprocess

from win_windows import diag_dir, find_pythonw

ROOT = pathlib.Path(__file__).resolve().parent
DATA = diag_dir(ROOT)
SHOT_INFO = DATA / "_webapp_shot.json"
SHOT = DATA / "_p7_media.png"
RESULT = DATA / "p7_probe_result.json"

JS = r"""(function(){
  var u = window.__ui; if(!u){return;} u.diagJs = {};
  var q = function(s){return document.querySelectorAll(s).length};
  setTimeout(function(){
    u.diagJs.diagNoAuto = window.__diagNoAutoMedia === true;
    u.diagJs.fileCards = q('.media-file');
    u.diagJs.downloadBtns = q('.media-download');
    u.diagJs.openBtns = q('.media-open');
    u.diagJs.thumbs0 = q('.mediathumb');
    u.diagJs.placeholders0 = q('.media-placeholder');
    u.diagJs.fileNames = Array.prototype.map.call(
      document.querySelectorAll('.media-file .fname'), function(n){return n.textContent});
    u.diagJs.fileExts = Array.prototype.map.call(
      document.querySelectorAll('.media-file .fext'), function(n){return n.textContent});
    var im = document.querySelector('.mediathumb');
    if (im) {
      im.click();
      u.diagJs.lightboxImg = !document.getElementById('lightboxModal').hidden
                             && !document.getElementById('lightboxImg').hidden;
      document.getElementById('btnLightboxClose').click();
      u.diagJs.lightboxClosed = document.getElementById('lightboxModal').hidden;
    }
    u.autoMediaCount = 22;                       // 本次最多再自动补 2 张
    u.diagJs.autoKick = window.__diagAutoMedia ? window.__diagAutoMedia() : null;
    var box = document.getElementById('msgs');   // 加载更早消息以覆盖视频条目
    box.scrollTop = 0;
    box.dispatchEvent(new Event('scroll'));
    setTimeout(function(){
      u.diagJs.videoCards = q('.media-video');
      u.diagJs.playBadges = q('.media-video .play-badge');
      u.diagJs.thumbs1 = q('.mediathumb');
      u.diagJs.placeholders1 = q('.media-placeholder');
      u.diagJs.autoCount = u.autoMediaCount;
      // 视频消息位于归档很早的位置，用诊断注入验证「预览图 → 点击播放」闭环
      var t = document.createElement('div');
      t.innerHTML = window.__diagMediaHtml({
        fid: 'probe_video', poster_fid: 'probe_poster', kind: 'video',
        category: 'video', uri: 'file:///probe.mp4',
        poster_uri: 'file:///probe_poster.jpg', key: 'probe_video.mp4',
        name: 'probe.mp4', ext: '.mp4', size: 1407723, hint: '分享视频'
      });
      var card = t.firstElementChild;
      var anchor = document.querySelector('.media-file');
      if (anchor && anchor.parentNode) anchor.parentNode.appendChild(card);
      else document.getElementById('msgs').appendChild(card);
      u.diagJs.videoCards = q('.media-video');
      u.diagJs.playBadges = q('.media-video .play-badge');
      u.diagJs.videoHasPoster = !!card.querySelector('img');
      u.diagJs.videoUri = card.getAttribute('data-video-uri') || '';
      u.diagJs.videoTitle = card.title || '';
      card.click();
      u.diagJs.videoLightbox = !document.getElementById('lightboxVideo').hidden;
      u.diagJs.lightboxVideoSrc = document.getElementById('lightboxVideo').getAttribute('src') || '';
      document.getElementById('btnLightboxClose').click();
      u.diagJs.videoStopped = document.getElementById('lightboxVideo').hidden
                              && !document.getElementById('lightboxVideo').getAttribute('src');
      if (anchor && anchor.scrollIntoView) anchor.scrollIntoView({block: 'center'});
    }, 1000);
  }, 200);
})()"""


def main() -> int:
    pyw = find_pythonw()
    if not pyw:
        print(json.dumps({"go": False, "error": "pythonw.exe 未找到"},
                         ensure_ascii=False))
        return 1
    for f in (SHOT_INFO, SHOT):
        if f.exists():
            f.unlink()
    cmd = [pyw, str(ROOT / "web_app.py"), "--shot", str(SHOT),
           "--auto-quit", "--diag-js", JS]
    try:
        p = subprocess.run(cmd, cwd=str(ROOT), timeout=120,
                           stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        rc = p.returncode
    except subprocess.TimeoutExpired:
        rc = -1
    info = json.loads(SHOT_INFO.read_text(encoding="utf-8")) if SHOT_INFO.exists() else {}
    ui = info.get("ui") or {}
    d = ui.get("diagJs") or {}
    names = d.get("fileNames") or []
    exts = d.get("fileExts") or []
    checks = {
        "clean_exit": rc == 0,
        "bridge_ready": bool(ui.get("ready")) and not ui.get("error"),
        "diag_mode_blocks_auto_network": d.get("diagNoAuto") is True,
        "file_cards_with_name_and_ext": (int(d.get("fileCards") or 0) > 0
                                         and any(len(str(n)) > 3 for n in names)
                                         and any(str(e) not in ("", "FILE") for e in exts)),
        "file_download_or_open_button": (int(d.get("downloadBtns") or 0)
                                         + int(d.get("openBtns") or 0)) > 0,
        "image_lightbox_opens_and_closes": (d.get("lightboxImg") is True
                                            and d.get("lightboxClosed") is True),
        "auto_thumbnails_loaded": (int(d.get("thumbs1") or 0) > int(d.get("thumbs0") or 0)
                                   or int(d.get("placeholders1") or 0)
                                   < int(d.get("placeholders0") or 0)),
        "auto_load_budget_bounded": int(d.get("autoCount") or 0) <= 24,
        "video_preview_cards": (int(d.get("videoCards") or 0) > 0
                                and int(d.get("playBadges") or 0) > 0
                                and d.get("videoHasPoster") is True),
        "video_click_plays_and_close_stops": (bool(d.get("videoUri"))
                                              and d.get("videoLightbox") is True
                                              and ".mp4" in str(d.get("lightboxVideoSrc") or "")
                                              and d.get("videoStopped") is True),
    }
    out = {"checks": checks, "diag": d, "ui": {
        k: ui.get(k) for k in ("mediaImgs", "mediaPlaceholders", "msgLinks",
                               "rows", "status", "windowBox")},
        "passed": sum(1 for v in checks.values() if v), "total": len(checks)}
    out["go"] = all(checks.values())
    RESULT.write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"P7 probe: {out['passed']}/{out['total']} " +
          ("Go" if out["go"] else "NO-GO"))
    for k, v in checks.items():
        if not v:
            print("  FAIL", k)
    return 0 if out["go"] else 1


if __name__ == "__main__":
    raise SystemExit(main())

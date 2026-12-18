"""Offline image preview regression probe, no account or archive access."""
import os
import sys
from pathlib import Path
os.environ['QT_QPA_PLATFORM'] = 'offscreen'
os.environ.setdefault('QTWEBENGINE_CHROMIUM_FLAGS', '--disable-gpu')
from PySide6.QtWidgets import QApplication
from PySide6.QtWebEngineWidgets import QWebEngineView
from PySide6.QtCore import QTimer
from PySide6.QtTest import QTest
from PySide6.QtCore import Qt, QPoint

app = QApplication([])
view = QWebEngineView()
view.resize(1100, 760)
view.show()
root = Path(__file__).resolve().parent / 'web'

def read(name):
    return (root / name).read_text(encoding='utf8')

html = read('index.html').replace('/*__STYLE__*/', read('style.css')).replace('/*__APP_JS__*/', read('app.js').replace('    bind();', '    bind(); return;'))
js = '''(async()=>{try{
const el=id=>document.getElementById(id), img=el('lightboxImg'), stage=el('imageStage'), tools=el('imageTools'), box=el('lightboxModal'), wait=()=>new Promise(r=>setTimeout(r,40));
let count=0;img.addEventListener('load',()=>count++);let thumb=new Image();thumb.className='mediathumb';el('msgs').append(thumb);let c=document.createElement('canvas');c.width=3600;c.height=2400;thumb.src=c.toDataURL();await thumb.decode();thumb.click();await img.decode();await wait();let fit=el('zoomValue').textContent;const check=(v,s)=>{if(!v)throw Error(s)};check(!tools.hidden && img.naturalWidth===3600 && img.getBoundingClientRect().width<=stage.clientWidth+1,'fit');
el('zoomActual').click();check(el('zoomValue').textContent==='100%','actual');stage.dispatchEvent(new WheelEvent('wheel',{deltaY:-100,clientX:400,clientY:320}));check(el('zoomValue').textContent==='120%','wheel');img.dispatchEvent(new MouseEvent('dblclick'));check(el('zoomValue').textContent===fit,'double');el('zoomIn').click();check(el('zoomValue').textContent!==fit,'plus');stage.click();check(box.hidden,'close');
for(let i=0;i<10;i++){thumb.click();check(!tools.hidden && el('zoomValue').textContent===fit,'reopen');document.dispatchEvent(new KeyboardEvent('keydown',{key:'Escape'}));check(box.hidden,'esc');await wait()};check(count===1,'reload '+count);c.width=200;c.height=350;thumb.src=c.toDataURL();thumb.click();await img.decode();await wait();check(img.naturalWidth===200 && el('zoomValue').textContent==='100%','switch');
stage.click();const video=document.createElement('button');video.className='media-video';video.dataset.videoUri='data:video/mp4;base64,AAAA';el('msgs').append(video);video.click();
check(!box.hidden && stage.hidden && tools.hidden && !el('lightboxVideo').hidden,'video mode');
el('btnLightboxClose').click();check(!el('lightboxVideo').hasAttribute('src'),'video cleanup');thumb.click();check(!tools.hidden && el('lightboxVideo').hidden,'back to image');
$('unused');for(let i=0;i<20;i++)el('zoomIn').click();check(el('zoomValue').textContent==='800%','max');for(let i=0;i<30;i++)el('zoomOut').click();check(el('zoomValue').textContent==='10%','min');el('btnLightboxClose').click();check(box.hidden,'button close');thumb.click();el('zoomIn').click();for(let i=0;i<12;i++)el('zoomIn').click();window.testResult='PASS fit='+fit+' total loads='+count+' 10 reopens + switch';}catch(e){window.testResult='FAIL '+e}})();'''

def finish(ok):
    print('drag', ok)
    app.exit(0 if ok else 1)

def done(s):
    if not s:
        QTimer.singleShot(150, lambda: view.page().runJavaScript('window.testResult', done))
        return
    print(s)
    if not s.startswith('PASS'):
        app.exit(1)
        return
    w = view.focusProxy()
    QTest.mousePress(w, Qt.LeftButton, Qt.NoModifier, QPoint(550, 360))
    QTest.mouseMove(w, QPoint(610, 400), 40)
    QTest.mouseRelease(w, Qt.LeftButton, Qt.NoModifier, QPoint(610, 400))
    QTimer.singleShot(200, lambda: view.page().runJavaScript("document.getElementById('lightboxImg').style.transform.includes('60px, 40px')", finish))

view.loadFinished.connect(lambda ok: (view.page().runJavaScript(js), done(None)))
view.setHtml(html)
QTimer.singleShot(10000, lambda: app.exit(2))
sys.exit(app.exec())

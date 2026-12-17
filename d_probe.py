"""Offline Qt interaction smoke test. Synthetic in-memory archive only."""
import os
import sys
from unittest.mock import patch
os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
os.environ.setdefault('QTWEBENGINE_CHROMIUM_FLAGS', '--disable-gpu')
from PySide6.QtWidgets import QApplication
from PySide6.QtCore import QTimer
import store, web_runtime, web_app


def main():
    app = QApplication([])
    db = store.connect(':memory:')
    def add(a,b):
        store.upsert_messages(db,[store.normalize_row(dict(mid=str(i), time='2026-12-15 12:00:00',content='sample '+str(i)), '11','A') for i in range(a,b)])
    add(100,260)
    from pathlib import Path
    runtime = web_runtime.Runtime(db,cfg_loader=lambda: {}, config_path=Path('test-fixture')/'config.json')
    def choose(group):
        assert group == '11'
        return {'ok':True,'item':{'name':'demo.png','path':'fixture','size':400,'width':1,'height':1,'preview':'data:image/gif;base64,R0lGODlhAQABAIAAAAAAAP///ywAAAAAAQABAAACAUwAOw=='}}
    runtime.pick_picture = choose
    add(260,263)
    html = web_app.compose_html(True).replace('window.__ui = st;', 'window.__ui = st; window.demoResult = renderResult; window.faceCheck = function(){var before=faces; faces={\"[哈哈]\":\"file:///test.png\"};var s=contentHtml(\"[哈哈][未知]<b> https://example.org\"); faces=before; return s.includes(\"wb-face\") && s.includes(\"[未知]&lt;b&gt;\") && s.includes(\"msg-link\");};')
    with patch.object(store,'connect',return_value=db), patch.object(web_runtime,'Runtime',return_value=runtime), patch.object(web_app,'ensure_visible'):
        view, api, _ = web_app.build_view(app,html,(1440,880))
    steps = iter([
        "__ui.viewedGroup === '11' && document.querySelectorAll('#msgs .newline').length===1 && __ui.rows.length===60",
        "faceCheck()",
        "btnFace.click();!facePanel.hidden && faceGrid.children.length>20 && (sendText.value='ab',sendText.setSelectionRange(1,1),faceGrid.firstChild.click(),sendText.value==='a'+faceGrid.firstChild.title+'b' && facePanel.hidden)",
        "btnFace.click();faceHint.click();!facePanel.hidden && !document.getElementById('closeFace') && (document.body.click(),facePanel.hidden)",
        "btnAttach.click();!attachPanel.hidden && !pickPicture.closest('.pop-head') && pickPicture.offsetWidth>=attachPanel.clientWidth-2 && pickPicture.offsetHeight>80 && (pickPicture.querySelector('svg').dispatchEvent(new MouseEvent('click',{bubbles:true})),true)",
        "attachPanel.hidden && removeAttachment.textContent.includes('demo.png') && !previewAttachment.hidden && (previewAttachment.click(),!lightboxModal.hidden)",
        "btnLightboxClose.click();removeAttachment.click();removeAttachment.hidden && previewAttachment.hidden && btnSend.disabled",
        "receiveMode.value==='full' && Array.from(receiveMode.options).map(o=>o.value).join(',')==='full,paused'",
        "scopeFrom.tagName==='BUTTON' && scopeTo.tagName==='BUTTON' && scopeFrom.value===scopeTo.value && scopeFrom.value.length===10 && scopeHours.textContent==='统计时间为当天4:00到次日3:59'",
        "scopeFrom.click();prevMonth.click();calendarDays.querySelector('button').click();!scopePicker.open && scopeFrom.value<scopeTo.value",
        "scopeTo.click();resetDay.click();scopeFrom.value===scopeTo.value && !scopePicker.open",
        "document.getElementById('msgs').scrollTop=0; true",
        "__ui.rows.length===120 && document.querySelectorAll('#msgs .msg').length===120 && document.getElementById('msgs').scrollTop>0",
        "btnHistory.click();historyTerm.value='sample 15';historyForm.requestSubmit();historyDialog.open",
        "hits.children.length===10 && (hits.children[0].click(),true)",
        "__ui.located==='159' && document.querySelector('#msgs .hl').dataset.mid==='159' && !jumpLatest.hidden && !historyDialog.open",
        'arrival',
        "__ui.arrivals===2 && __ui.located==='159' && !jumpLatest.hidden && document.querySelector('#msgs .hl').dataset.mid==='159'",
        'jumpLatest.click();true',
        "!__ui.located && __ui.rows.at(-1).mid==='264' && jumpLatest.hidden",
        "demoResult('## First\\n\\n**bold** <b>sample</b>\\n\\n|a|b|\\n|---|---|\\n|1|2|\\n\\n## Next\\n\\n'+('- item\\n').repeat(250),'2026-12-01 至 2026-12-17 · long-model-name-example');resultMeta.getBoundingClientRect().top>=resultHeading.getBoundingClientRect().bottom && resultHeading.offsetHeight<26 && resultCard.scrollWidth<=resultCard.clientWidth+1 && (btnRead.click(),reportReader.open)",
        "readerText.querySelectorAll('h2').length===2 && !!readerText.querySelector('table') && !!readerText.querySelector('strong') && !readerText.querySelector('b,img,script') && readerOutline.children.length===2 && readerText.scrollHeight>readerText.clientHeight",
        "readerOutline.lastElementChild.click();readerText.scrollTop>0",
        "readerMode.click();readerText.textContent===__ui.lastResult && !readerText.childElementCount && (readerMode.click(),!!readerText.querySelector('table'))",
        'resize',
        'reportReader.getBoundingClientRect().right<=innerWidth && readerText.clientWidth>0',
        'closeReader.click();btnHistory.click();historyDialog.open && historyDialog.getBoundingClientRect().right<=innerWidth',
        'closeHistory.click();!historyDialog.open && !__ui.error'
    ])
    def step():
        code = next(steps,None)
        if code is None:
            print('PASS Qt 1440x880, 800x640'); app.exit(0); return
        if code=='arrival':
            assert store.unread_map(db)['11']==3
            add(263,265)
            api._emit({'type':'task_done','action':'poll','result':{'ok':True,'new_total':2,'results':[{'ok':True,'group_id':'11','group':'A','new':2}]}})
            code='true'
        elif code=='resize':
            view.resize(800,640); code='true'
        def check(value):
            if value is not True:
                print('FAIL',code,value);app.exit(1);return
            QTimer.singleShot(220,step)
        view.page().runJavaScript(code,check)
    QTimer.singleShot(1300,step)
    QTimer.singleShot(15000,lambda:app.exit(2))
    return app.exec()


if __name__=='__main__':
    sys.exit(main())

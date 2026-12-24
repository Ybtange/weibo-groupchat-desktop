"""原生阅读窗口。网络任务沿用桥接层退出管理，不向聊天渲染进程发送配图。"""
from base64 import b64decode
from html import escape

from PySide6.QtCore import Qt, QUrl, Signal, Slot
from PySide6.QtGui import QImage, QPixmap, QTextDocument, QPainter
from PySide6.QtWidgets import (QDialog, QGraphicsScene, QGraphicsView, QHBoxLayout,
    QLabel, QLineEdit, QPushButton, QTextBrowser, QVBoxLayout)


class ZoomView(QGraphicsView):
    def __init__(self, parent):
        super().__init__(parent)
        self.setScene(QGraphicsScene(self))
        self.setDragMode(QGraphicsView.ScrollHandDrag)
        self.setTransformationAnchor(QGraphicsView.AnchorUnderMouse)
        self.setRenderHint(QPainter.SmoothPixmapTransform)
        self.auto_fit = True

    def fit(self):
        self.auto_fit = True
        self.fitInView(self.sceneRect(), Qt.KeepAspectRatio)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if self.auto_fit and not self.sceneRect().isEmpty():
            self.fit()

    def zoom(self, factor):
        self.auto_fit = False
        scale = self.transform().m11()
        factor = min(8, max(.05, scale * factor)) / scale
        self.scale(factor, factor)

    def wheelEvent(self, event):
        delta = event.angleDelta().y() or event.pixelDelta().y()
        if delta:
            self.zoom(1.2 if delta > 0 else 1/1.2)
        event.accept()

    def mouseDoubleClickEvent(self, event):
        if self.auto_fit:
            self.auto_fit = False
            self.resetTransform()
        else:
            self.fit()


def prepare(result):
    # 解码和缩略图生成在工作线程；GUI 线程只接收 Qt 图像和纯文本。
    for post in result.get('posts', []):
        for item in post['images']:
            uri = item.pop('uri', '')
            if not uri:
                continue
            raw = b64decode(uri.partition(',')[2])
            image = QImage.fromData(raw, 'JPEG')
            if image.isNull():
                item['state'] = 'failed'
                continue
            item['jpeg'] = raw
            side=min(image.width(),image.height())
            square=image.copy((image.width()-side)//2,(image.height()-side)//2,side,side)
            item['thumb']=square.scaled(260,260,Qt.KeepAspectRatio,Qt.SmoothTransformation)
    return result


class ReaderWindow(QDialog):
    completed = Signal(object)
    imageDone = Signal(int,object)

    def __init__(self, api):
        super().__init__(None, Qt.Window)
        self.api = api
        self.setWindowTitle('微博阅读')
        self.resize(760, 760)
        self.setMinimumSize(430, 320)
        self.setStyleSheet('QDialog{background:#f7f8fa} QLineEdit,QTextBrowser,QPushButton{background:white;color:#202832;border:1px solid #dde2ea;border-radius:8px;padding:8px} QPushButton:hover{border-color:#e16b21} QPushButton:disabled{color:#89919d} QLabel{color:#566476}')
        layout = QVBoxLayout(self)
        layout.setContentsMargins(16,16,16,16)
        row = QHBoxLayout()
        layout.addLayout(row)
        self.url = QLineEdit()
        self.url.setMaxLength(2048)
        self.url.setPlaceholderText('粘贴微博详情链接或数字 MID')
        self.go = QPushButton('阅读')
        self.public = QPushButton('读公开页')
        back = QPushButton('返回群聊')
        for widget in (self.url,self.go,self.public,back):
            row.addWidget(widget)
            if isinstance(widget,QPushButton):
                widget.setAutoDefault(False)
        self.note = QLabel('独立阅读 · 可同时查看群聊，按 Esc 关闭')
        self.note.setTextFormat(Qt.PlainText)
        self.note.setWordWrap(True)
        layout.addWidget(self.note)
        self.body = QTextBrowser()
        self.body.setOpenLinks(False)
        self.body.setOpenExternalLinks(False)
        self.body.anchorClicked.connect(self.follow)
        self.body.setStyleSheet('QTextBrowser{font:16px "Microsoft YaHei";padding:14px;selection-background-color:#ffe2cb;selection-color:#182230}')
        layout.addWidget(self.body,1)
        self.url.returnPressed.connect(self.load)
        self.go.clicked.connect(lambda: self.load())
        self.public.clicked.connect(lambda: self.load(True))
        back.clicked.connect(self.close)
        self.completed.connect(self.finish, Qt.QueuedConnection)
        self.links = {}
        self.photos = {}
        self.image_serial = 0
        self.imageDone.connect(self.show_full,Qt.QueuedConnection)
        self.zoom = None
        self.pending_url = ''
        self.busy = False
        self.stopping = False

    def present(self, link):
        if self.isMinimized():
            self.showNormal()
        self.show()
        self.raise_()
        self.activateWindow()
        if link:
            if self.busy:
                self.pending_url = link
                self.note.setText('正在完成上一次读取，随后打开最新链接…')
            else:
                self.url.setText(link)
                self.load()
        elif not self.busy:
            self.url.setFocus()
            self.url.selectAll()

    def hideEvent(self,event):
        self.pending_url = ''
        if self.zoom:
            self.zoom.close()
        super().hideEvent(event)

    def load(self, public=False):
        link = self.url.text().strip()
        if self.busy or not link or self.stopping:
            return
        if self.zoom:
            self.zoom.close()
        self.busy = True
        for widget in (self.url,self.go,self.public):
            widget.setEnabled(False)
        self.note.setText('正在读取正文并核对配图…')
        self.body.clear()
        self.links.clear()
        self.photos.clear()
        def done(result):
            try:
                result = prepare(result)
            except Exception:
                result = {'ok':False,'error':'配图处理失败，请重新阅读'}
            self.completed.emit(result)
        reply = self.api.submit('read_post',completion=done,
            native_job=lambda:self.api.bridge.runtime.read_post(link,public,native=True))
        if not reply.get('accepted'):
            self.finish(reply)

    @Slot(object)
    def finish(self, result):
        if self.stopping:
            return
        self.busy = False
        for widget in (self.url,self.go,self.public):
            widget.setEnabled(True)
        if self.pending_url:
            link,self.pending_url = self.pending_url,''
            self.url.setText(link)
            self.load()
            return
        if not result.get('ok'):
            self.note.setText(result.get('error') or '加载失败，请重试')
            return
        posts = result['posts']
        self.posts=posts
        self.render_posts(posts)

    def render_posts(self,posts):
        self.note.setText('公开页可能不含转发原文，请使用原博链接。' if posts[0]['source']!='微博' else '点击图片放大 · 滚轮缩放 · 双击查看实际尺寸')
        doc = QTextDocument(self.body)
        doc.setDefaultFont(self.body.font())
        doc.setDefaultStyleSheet('p{line-height:155%} a{color:#bd510d} .meta{font-size:13px;color:#647182}')
        out = []
        states = {'placeholder':'疑似占位图','missing':'未提供图片','denied':'不可访问','failed':'加载失败','redirect_placeholder':'服务端重定向至占位图，无法确认原图是否已删除'}
        for n,p in enumerate(posts):
            if n:
                out.append('<hr>')
            out.append('<h3>'+('转发原文 · ' if n else '')+escape(p['author'])+'</h3>')
            out.append('<p class="meta">'+escape(f"{p['date']} · {p['source']} · MID {p['mid']}")+'</p>')
            out.append('<p>'+escape(p['text'] or '（无文字正文）').replace('\n','<br>')+'</p>')
            if p.get('text_state')=='full':
                out.append('<p class="meta">已展开全文</p>')
            elif p.get('long'):
                out.append('<p>当前显示摘要 · <a href="retry:full">重试加载全文</a></p>')
            shown = 0
            if p['images']:
                out.append('<table width="100%" cellspacing="5" cellpadding="2">')
            for i,im in enumerate(p['images'],1):
                if i%3==1:
                    out.append('<tr>')
                out.append('<td width="33%" align="center" valign="middle" bgcolor="#f4f6fa">')
                key = f'photo:{n}-{i}'
                title = escape(f"第 {i} 张 · {im['source']}")
                if 'thumb' in im or im.get('variants'):
                    self.photos[key] = im
                if 'thumb' in im:
                    shown += 1
                    doc.addResource(QTextDocument.ImageResource,QUrl(key),im['thumb'])
                    out.append(f'<a href="{key}"><img width="96" height="96" src="{key}"></a><br><span class="meta">{title}</span>')
                else:
                    code = ' · HTTP '+str(im['http_status']) if 'http_status' in im else ''
                    out.append(f'<span class="meta">{title}{code}<br>{states.get(im["state"],"未显示")}</span>')
                    if im.get('variants'):
                        out.append(f'<br><a href="{key}">重试此图</a>')
                out.append('</td>')
                if i%3==0:
                    out.append('</tr>')
            if p['images']:
                if len(p['images'])%3:
                    out.append('<td width="33%"></td>'*(3-len(p['images'])%3)+'</tr>')
                out.append('</table>')
            label = f'已显示 {shown} / {p["count"]} 张' if p['count'] else '未返回配图'
            out.append(f'<p class="meta">{label}')
            for field,caption in [('url','打开原帖'),('news','新浪新闻')]:
                key = f'source:{n}-{field}'
                self.links[key] = p[field]
                out.append(f'　<a href="{key}">{caption}</a>')
            out.append('</p>')
        doc.setHtml(''.join(out))
        self.body.setDocument(doc)
        self.body.verticalScrollBar().setValue(0)
        if not self.zoom:
            self.body.setFocus()

    def follow(self, target):
        key = target.toString()
        if key=='retry:full':
            self.load()
        elif key in self.links:
            self.api.bridge.runtime.open_link(self.links[key])
        elif key in self.photos:
            if self.zoom:
                self.zoom.close()
            self.zoom = QDialog(self)
            self.zoom.setAttribute(Qt.WA_DeleteOnClose)
            self.zoom.setWindowTitle('图片查看 · 滚轮缩放 / 拖动平移 / 双击切换')
            self.zoom.resize(880,700)
            panel = self.zoom
            panel.finished.connect(lambda _: setattr(self,'zoom',None) if self.zoom is panel else None)
            canvas = ZoomView(panel)
            layout=QVBoxLayout(panel)
            layout.addWidget(canvas)
            im=self.photos[key]
            self.canvas=canvas
            self.retry=QPushButton('重新加载原图')
            self.retry.setAutoDefault(False)
            self.retry.clicked.connect(lambda:self.request_full(key))
            layout.addWidget(self.retry)
            self.retry.hide()
            self.image_serial+=1
            panel.show()
            if 'jpeg' in im:
                pix=QPixmap()
                pix.loadFromData(im['jpeg'])
                canvas.scene().addPixmap(pix)
                canvas.fit()
                panel.setWindowTitle('预览图 · '+im['size']+' · '+im['source'])
            if im.get('variants'):
                self.request_full(key)

    def request_full(self,key):
        from weibo_reader import Reader
        variants=self.photos[key]['variants']
        self.image_serial+=1
        token=self.image_serial
        self.retry.hide()
        self.zoom.setWindowTitle('正在加载原图…')
        def fetch():
            result=Reader({}).full_image(variants)
            if result.get('ok'):
                result['image']=QImage.fromData(result['raw'])
                result['key']=key
                image=result['image']
                side=min(image.width(),image.height())
                result['thumb']=image.copy((image.width()-side)//2,(image.height()-side)//2,side,side).scaled(260,260,Qt.KeepAspectRatio,Qt.SmoothTransformation)
            return result
        reply=self.api.submit('native_photo',native_job=fetch,completion=lambda r:self.imageDone.emit(token,r))
        if not reply.get('accepted'):
            self.show_full(token,reply)

    @Slot(int,object)
    def show_full(self,token,result):
        if self.stopping or token!=self.image_serial or not self.zoom:
            return
        image=result.get('image')
        if image is None or image.isNull():
            self.zoom.setWindowTitle('原图未加载 · 当前为预览图' if self.canvas.scene().items() else '图片未加载')
            self.retry.show()
            return
        item=self.photos[result['key']]
        if 'thumb' not in item:
            item.update(thumb=result['thumb'],jpeg=result['raw'],state='ready',size=f'{image.width()} × {image.height()}')
            scroll=self.body.verticalScrollBar().value()
            self.render_posts(self.posts)
            self.body.verticalScrollBar().setValue(scroll)
        canvas=self.canvas
        canvas.scene().clear()
        canvas.scene().addPixmap(QPixmap.fromImage(image))
        canvas.scene().setSceneRect(canvas.scene().itemsBoundingRect())
        canvas.fit()
        if image.height()>2*image.width():
            canvas.zoom(min(1, (canvas.viewport().width()-20)/image.width())/canvas.transform().m11())
            canvas.verticalScrollBar().setValue(0)
        if result['kind'] in ('thumbnail','bmiddle'):
            self.retry.show()
        label={'original':'微博原图','thumbnail':'预览图','bmiddle':'预览图'}.get(result['kind'],'高清图')
        self.zoom.setWindowTitle(f'{label} · {image.width()} × {image.height()} · 滚轮缩放 / 拖动平移')


def attach_reader(view, api):
    view.reader_window = None
    def present(link):
        if view.reader_window is None:
            view.reader_window = ReaderWindow(api)
        view.reader_window.present(link)
    api.reader_handler = present

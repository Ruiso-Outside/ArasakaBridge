"""
Apps do Windows: interface (PySide6 / Qt 6).
"""
from __future__ import annotations

import sys
import time
from pathlib import Path

from PySide6.QtCore import QObject, QProcess, QProcessEnvironment, QSize, QThread, QTimer, Qt, Signal
from PySide6.QtGui import QAction, QIcon, QTextCursor
from PySide6.QtWidgets import (QApplication, QButtonGroup, QCheckBox, QComboBox, QDialog, QFileDialog, QFormLayout,
                               QFrame, QGridLayout, QHBoxLayout, QLabel, QLineEdit, QListWidget, QListWidgetItem,
                               QMainWindow, QMenu, QMessageBox, QPlainTextEdit, QPushButton, QSizePolicy, QSplitter,
                               QStackedWidget, QToolButton, QVBoxLayout, QWidget)

from . import core
from . import fx
from .kit import (ACCENT_HI, BG1, ERR, OK, BaseDialog, HeroBanner, Indicator, Page, Panel, SidebarBrand, StatusCard,
                  button, fade, label, load_fonts, logo_pixmap, sized, stylesheet, toast_style)
from .core import APP_NAME, VERSION, App, Command, Config, Container



# ================================================================ execucao de processos
class Runner(QObject):
    """Fila de comandos. Comandos 'detached' (apps do usuario) saem da fila e
    continuam rodando mesmo se o Apps do Windows fechar; a saida vai para um log."""

    line = Signal(str, str)          # texto, tipo: out | sys | err | ok
    busy = Signal(bool, str)

    def __init__(self, cfg: Config):
        super().__init__()
        self.cfg = cfg
        self.batches: list[tuple[list[Command], object]] = []
        self.proc: QProcess | None = None
        self.current: Command | None = None
        self.remaining: list[Command] = []
        self.on_done = None
        self.logf = None

    def _log(self, text: str):
        try:
            if self.logf is None:
                self.logf = open(core.log_file(), "a", encoding="utf-8")
            self.logf.write(text + "\n")
            self.logf.flush()
        except OSError:
            pass

    def emit(self, text: str, kind: str = "out"):
        self.line.emit(text, kind)
        self._log(text)

    def run(self, cmds: list[Command], on_done=None):
        if not cmds:
            return
        self.batches.append((list(cmds), on_done))
        if self.proc is None and not self.remaining:
            self._next_batch()

    def is_busy(self) -> bool:
        return self.proc is not None

    def _next_batch(self):
        if not self.batches:
            self.busy.emit(False, "")
            return
        cmds, self.on_done = self.batches.pop(0)
        self.remaining = cmds
        self._next()

    def _env(self, cmd: Command) -> QProcessEnvironment:
        env = QProcessEnvironment.systemEnvironment()
        for k, v in (cmd.env or {}).items():
            env.insert(k, str(v))
        return env

    def _next(self):
        if not self.remaining:
            cb, self.on_done = self.on_done, None
            if cb:
                cb(True)
            self._next_batch()
            return
        cmd = self.remaining.pop(0)
        stamp = time.strftime("%H:%M:%S")
        self.emit(f"[{stamp}] >> {cmd.label}", "sys")
        self.emit(f"$ {cmd.display()}", "dim")
        if cmd.detached:
            self._start_detached(cmd)
            QTimer.singleShot(0, self._next)
            return
        self.current = cmd
        self.proc = QProcess(self)
        self.proc.setProcessChannelMode(QProcess.MergedChannels)
        self.proc.setProcessEnvironment(self._env(cmd))
        if cmd.cwd:
            self.proc.setWorkingDirectory(cmd.cwd)
        self.proc.readyReadStandardOutput.connect(self._read)
        self.proc.finished.connect(self._finished)
        self.proc.errorOccurred.connect(self._error)
        self.busy.emit(True, cmd.label)
        self.proc.start(cmd.argv[0], cmd.argv[1:])

    def _start_detached(self, cmd: Command):
        p = QProcess()
        p.setProgram(cmd.argv[0])
        p.setArguments(cmd.argv[1:])
        p.setProcessEnvironment(self._env(cmd))
        if cmd.cwd:
            p.setWorkingDirectory(cmd.cwd)
        logp = core.LOGS / ("app-" + core.slugify(cmd.label)[:60] + ".log")
        core.LOGS.mkdir(parents=True, exist_ok=True)
        p.setStandardOutputFile(str(logp))
        p.setStandardErrorFile(str(logp), QProcess.Append)
        ok, pid = p.startDetached()
        if ok:
            self.emit(f"   iniciado (pid {pid}) · log: {logp}", "ok")
        else:
            self.emit(f"   !! falha ao iniciar {cmd.argv[0]}", "err")

    def _read(self):
        if not self.proc:
            return
        data = bytes(self.proc.readAllStandardOutput()).decode("utf-8", errors="replace")
        for ln in data.replace("\r", "\n").splitlines():
            if ln.strip():
                self.emit("   " + ln, "out")

    def _error(self, err):
        if err == QProcess.FailedToStart and self.current:
            self.emit(f"   !! não foi possível iniciar '{self.current.argv[0]}' (esta instalado?)", "err")
            self._finish(127)

    def _finished(self, code, _status):
        self._read()
        self._finish(code)

    def _finish(self, code):
        if self.proc is None:
            return
        self.proc.deleteLater()
        self.proc = None
        label_ = self.current.label if self.current else ""
        self.current = None
        if code == 0:
            self.emit(f"   ✓ pronto · {label_}", "ok")
            self._next()
        else:
            self.emit(f"   !! FALHOU (código {code}) · {label_}", "err")
            self.remaining = []
            cb, self.on_done = self.on_done, None
            if cb:
                cb(False)
            self._next_batch()

    def stop(self):
        if self.proc:
            self.proc.kill()


class Console(QWidget):
    def __init__(self, runner: Runner):
        super().__init__()
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.setSpacing(0)
        bar = QFrame()
        bar.setObjectName("consoleBar")
        bl = QHBoxLayout(bar)
        bl.setContentsMargins(14, 4, 8, 4)
        self.dot = Indicator(True)
        bl.addWidget(self.dot)
        self.title = label("Terminal: pronto", "muted", size=14, bold=True)
        bl.addWidget(self.title)
        bl.addStretch()
        bl.addWidget(button("Parar", "ghost", runner.stop, "Interrompe a tarefa atual"))
        bl.addWidget(button("Limpar", "ghost", lambda: self.text.clear()))
        self.toggle_btn = button("Recolher", "ghost", self.toggle)
        bl.addWidget(self.toggle_btn)
        lay.addWidget(bar)
        self.text = QPlainTextEdit()
        self.text.setObjectName("console")
        self.text.setReadOnly(True)
        self.text.setMaximumBlockCount(4000)
        lay.addWidget(self.text)
        runner.line.connect(self.append)
        runner.busy.connect(self.on_busy)
        self.append(f"{APP_NAME} v{VERSION} · pronto", "sys")
        if core.DEMO:
            self.append("Modo demonstração: nenhum comando real é executado", "err")

    COLORS = {"out": "#a9aabd", "sys": ACCENT_HI.name(), "err": ERR.name(), "ok": OK.name(), "dim": "#818298"}

    def append(self, text: str, kind: str = "out"):
        color = self.COLORS.get(kind, "#a9aabd")
        esc = text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
        weight = "700" if kind in ("sys", "ok") else "400"
        self.text.appendHtml(f'<span style="color:{color};font-weight:{weight};white-space:pre">{esc}</span>')
        self.text.moveCursor(QTextCursor.End)

    def on_busy(self, busy: bool, what: str):
        self.dot.set_ok(not busy)
        self.title.setText(f"Terminal: executando {what}" if busy else "Terminal: pronto")
        if busy and not self.text.isVisible():
            self.toggle()

    def toggle(self):
        vis = not self.text.isVisible()
        self.text.setVisible(vis)
        self.toggle_btn.setText("Recolher" if vis else "Expandir")


class CheckWorker(QThread):
    done = Signal(list)

    def run(self):
        try:
            self.done.emit(core.system_checks())
        except Exception as e:  # noqa: BLE001
            self.done.emit([core.Check("erro", "Erro", False, str(e))])


# ================================================================ dialogos
class NewContainerDialog(BaseDialog):
    def __init__(self, parent, cfg: Config, suggested=""):
        super().__init__(parent, "Novo container", "Um ambiente Windows isolado para seus programas")
        form = QFormLayout()
        form.setSpacing(12)
        self.name = QLineEdit(suggested or "Trabalho")
        self.name.setPlaceholderText("ex.: Ferramentas, Office, Jogos")
        form.addRow(label("Nome", "muted", bold=True), self.name)
        self.arch = QComboBox()
        self.arch.addItem("64-bit (recomendado)", "win64")
        self.arch.addItem("32-bit (apps muito antigos)", "win32")
        form.addRow(label("Arquitetura", "muted", bold=True), self.arch)
        self.lay.addLayout(form)
        self.rec = QCheckBox("Instalar componentes recomendados (DXVK, fontes, Visual C++, Windows 10)")
        self.rec.setChecked(cfg["fonts_new"])
        self.lay.addWidget(self.rec)
        self.lay.addWidget(label("Os componentes são baixados pelo Winetricks e podem levar alguns minutos.",
                                 "dim", wrap=True))
        self.add_buttons("Criar container")

    def values(self):
        verbs = [v for v, _d, rec in core.WINETRICKS_VERBS if rec] if self.rec.isChecked() else []
        return self.name.text().strip(), self.arch.currentData(), verbs


class WinetricksDialog(BaseDialog):
    def __init__(self, parent, container: Container):
        super().__init__(parent, "Componentes", f"Winetricks no container {container.name}")
        self.boxes = []
        grid = QGridLayout()
        grid.setVerticalSpacing(8)
        for i, (verb, desc, _rec) in enumerate(core.WINETRICKS_VERBS):
            cb = QCheckBox(desc)
            cb.setProperty("verb", verb)
            cb.setToolTip(verb)
            grid.addWidget(cb, i, 0)
            self.boxes.append(cb)
        self.lay.addLayout(grid)
        self.extra = QLineEdit()
        self.extra.setPlaceholderText("outros verbos do winetricks, separados por espaço (ex.: vcrun2019 dotnet6)")
        self.lay.addWidget(self.extra)
        self.add_buttons("Instalar")

    def verbs(self):
        v = [cb.property("verb") for cb in self.boxes if cb.isChecked()]
        return v + self.extra.text().split()


class RunFileDialog(BaseDialog):
    NEW = "__new__"

    def __init__(self, parent, path: str, containers: list[Container], preselect: str = ""):
        super().__init__(parent, "Executar arquivo", Path(path).name)
        self.path = path
        form = QFormLayout()
        form.setSpacing(12)
        self.combo = QComboBox()
        for c in containers:
            self.combo.addItem(c.name, c.slug)
        self.combo.addItem("+ Novo container...", self.NEW)
        if preselect:
            i = self.combo.findData(preselect)
            if i >= 0:
                self.combo.setCurrentIndex(i)
        form.addRow(label("Container", "muted", bold=True), self.combo)
        self.args = QLineEdit()
        self.args.setPlaceholderText("opcional")
        form.addRow(label("Argumentos", "muted", bold=True), self.args)
        self.lay.addLayout(form)
        self.add_to_list = QCheckBox("Adicionar a lista de programas (para .exe portátil, sem instalador)")
        is_installer = any(k in Path(path).name.lower() for k in ("setup", "install", "instal")) or \
            path.lower().endswith(".msi")
        self.add_to_list.setChecked(not is_installer)
        self.lay.addWidget(self.add_to_list)
        self.add_buttons("Executar")


# ================================================================ paginas
class DashboardPage(Page):
    def __init__(self, win):
        super().__init__(win, "O que está instalado", "Ambiente de compatibilidade para programas Windows")
        self.grid = QGridLayout()
        self.grid.setSpacing(14)
        self.lay.addLayout(self.grid)
        self.wait = label("Verificando sistema...", "muted", bold=True)
        self.grid.addWidget(self.wait, 0, 0)

        self.lay.addSpacing(6)
        self.lay.addWidget(label("Ações rápidas", "section"))
        row = QHBoxLayout()
        row.setSpacing(12)
        row.addWidget(button("▶  Abrir Roblox Studio", "primary", win.open_studio))
        row.addWidget(button("Executar .exe ou .msi", None, win.pick_and_run))
        row.addWidget(button("Novo container", None, win.new_container))
        row.addWidget(button("Verificar de novo", "ghost", self.refresh))
        row.addStretch()
        self.lay.addLayout(row)

        info = Panel(radius=8, fill=BG1)
        il = QVBoxLayout(info)
        il.setContentsMargins(20, 16, 20, 16)
        il.addWidget(label("Como funciona", "section"))
        il.addWidget(label(
            "O Apps do Windows usa o Wine para rodar programas Windows no Linux. Cada container é um 'mini Windows' "
            "separado (C:\\, registro, programas). Instale o programa uma vez dentro de um container e depois "
            "abra pela aba Aplicativos ou pelo menu do Zorin. Para o Roblox Studio o Apps do Windows usa o Vinegar, "
            "que aplica as correções específicas que o Studio precisa.", "muted", wrap=True))
        self.lay.addWidget(info)
        self.lay.addStretch()
        self.worker = None

    def refresh(self):
        if self.worker and self.worker.isRunning():
            return
        self.worker = CheckWorker()
        self.worker.done.connect(self.show_checks)
        self.worker.start()

    def show_checks(self, checks):
        while self.grid.count():
            it = self.grid.takeAt(0)
            if it.widget():
                it.widget().deleteLater()
        for i, ch in enumerate(checks):
            self.grid.addWidget(StatusCard(ch, self.win.install_dep), i // 2, i % 2)
        self.win.set_link_status(all(c.ok or c.optional for c in checks))


class RobloxPage(Page):
    def __init__(self, win):
        super().__init__(win, "Roblox Studio", "Desenvolvimento Roblox no Linux via Vinegar")
        self.hero = HeroBanner("Roblox Studio", "Pelo Vinegar, direto no Linux")
        self.lay.addWidget(self.hero)

        row = QHBoxLayout()
        row.setSpacing(12)
        self.btn_open = button("▶  Abrir Roblox Studio", "primary", win.open_studio)
        self.btn_open.setMinimumHeight(48)
        sized(self.btn_open, 18, True)
        self.btn_install = button("Instalar Vinegar e Roblox Studio", "primary", lambda: win.install_dep("vinegar"))
        self.btn_install.setMinimumHeight(48)
        sized(self.btn_install, 18, True)
        row.addWidget(self.btn_open, 2)
        row.addWidget(self.btn_install, 2)
        self.lay.addLayout(row)

        tools = QGridLayout()
        tools.setSpacing(10)
        self.tool_buttons = [
            button("Configurar Vinegar", None, lambda: win.runner.run([core.cmd_vinegar_manager()]),
                   "Abre a janela do Vinegar (renderizador, FFlags, versão do Studio)"),
            button("Atualizar", None, lambda: win.runner.run([core.cmd_flatpak_update(core.VINEGAR_ID)],
                                                            lambda ok: self.refresh())),
            button("Encerrar Studio", None, lambda: win.runner.run([core.cmd_flatpak_kill(core.VINEGAR_ID)])),
            button("Pasta de dados", None, lambda: win.open_path(core.vinegar_data_dirs()["data"])),
            button("Pasta de configuração", None, lambda: win.open_path(core.vinegar_data_dirs()["config"])),
            button("Desinstalar", "danger", self.uninstall),
        ]
        for i, b in enumerate(self.tool_buttons):
            tools.addWidget(b, i // 3, i % 3)
        self.lay.addLayout(tools)

        cols = QHBoxLayout()
        cols.setSpacing(14)
        tips = Panel(radius=8)
        tl = QVBoxLayout(tips)
        tl.setContentsMargins(20, 16, 20, 16)
        tl.addWidget(label("Dicas", "section"))
        for t in [
            "•  Primeira abertura: o Vinegar baixa o Studio e prepara o Wine (alguns minutos).",
            "•  Login: o Studio abre o navegador; depois de entrar, ele volta sozinho para o Studio.",
            "•  Tela preta ou travando? Em Configurar Vinegar troque o renderizador (D3D11 / Vulkan).",
            "•  Use os drivers Vulkan da sua GPU (veja O que está instalado).",
            "•  Plugins e arquivos locais ficam em Pasta de dados.",
        ]:
            tl.addWidget(label(t, "muted", wrap=True))
        cols.addWidget(tips, 3)

        warn = Panel(radius=8, border=fade(ERR, .6), fill=BG1)
        wl = QVBoxLayout(warn)
        wl.setContentsMargins(20, 16, 20, 16)
        wl.addWidget(label("Jogar Roblox", "section"))
        wl.addWidget(label(
            "O Roblox Player (jogos) bloqueia o Wine com o anti-cheat. Para jogar, use o Sober, que roda a "
            "versão Android do Roblox no Linux.", "muted", wrap=True))
        self.btn_sober = button("Instalar Sober", None, lambda: win.install_dep("sober"))
        wl.addWidget(self.btn_sober)
        wl.addStretch()
        cols.addWidget(warn, 2)
        self.lay.addLayout(cols)
        self.lay.addStretch()

    def refresh(self):
        ok, ver = core.flatpak_info(core.VINEGAR_ID)
        self.btn_open.setVisible(ok)
        self.btn_install.setVisible(not ok)
        for b in self.tool_buttons:
            b.setEnabled(ok)
        self.hero.set_status(f"Vinegar {ver} · pronto para usar" if ok else "Vinegar não instalado", ok)
        sober, _ = core.flatpak_info(core.SOBER_ID)
        try:
            self.btn_sober.clicked.disconnect()
        except (RuntimeError, TypeError):
            pass
        if sober:
            self.btn_sober.setText("Abrir Sober")
            self.btn_sober.clicked.connect(
                lambda: self.win.runner.run([Command(["flatpak", "run", core.SOBER_ID], "abrir Sober",
                                                     detached=True)]))
        else:
            self.btn_sober.setText("Instalar Sober")
            self.btn_sober.clicked.connect(lambda: self.win.install_dep("sober"))

    def uninstall(self):
        if self.win.confirm("Desinstalar Vinegar",
                            "Remover o Vinegar e o Roblox Studio deste computador?\n"
                            "Seus jogos/places publicados continuam na nuvem da Roblox."):
            self.win.runner.run([core.cmd_flatpak_uninstall(core.VINEGAR_ID)], lambda ok: self.refresh())


class AppsPage(Page):
    def __init__(self, win):
        super().__init__(win, "Aplicativos", "Containers Windows e programas instalados")
        body = QHBoxLayout()
        body.setSpacing(16)

        left = QVBoxLayout()
        left.addWidget(label("Containers", "section"))
        self.list = QListWidget()
        self.list.setFixedWidth(250)
        self.list.currentItemChanged.connect(lambda *_: self.show_container())
        left.addWidget(self.list, 1)
        left.addWidget(button("+  Novo container", "primary", win.new_container))
        body.addLayout(left)

        self.right = QStackedWidget()
        # vazio
        empty = Panel(radius=8)
        el = QVBoxLayout(empty)
        el.setContentsMargins(40, 40, 40, 40)
        el.addStretch()
        lg = QLabel()
        lg.setPixmap(logo_pixmap(90))
        lg.setAlignment(Qt.AlignCenter)
        el.addWidget(lg)
        t = label("Nenhum container", None, 26, True)
        t.setAlignment(Qt.AlignCenter)
        el.addWidget(t)
        d = label("Crie um container para instalar seus programas Windows.", "muted")
        d.setAlignment(Qt.AlignCenter)
        el.addWidget(d)
        b = button("Criar primeiro container", "primary", win.new_container)
        el.addWidget(b, 0, Qt.AlignCenter)
        el.addStretch()
        self.right.addWidget(empty)

        # detalhe
        det = QWidget()
        dl = QVBoxLayout(det)
        dl.setContentsMargins(0, 0, 0, 0)
        dl.setSpacing(12)
        self.c_title = label("", None, 28, True)
        dl.addWidget(self.c_title)
        self.c_meta = label("", "muted")
        self.c_meta.setTextInteractionFlags(Qt.TextSelectableByMouse)
        self.c_meta.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Preferred)
        dl.addWidget(self.c_meta)
        bar = QHBoxLayout()
        bar.setSpacing(8)
        bar.addWidget(button("Instalar programa", "primary", self.install_program,
                             "Escolha o instalador .exe ou .msi"))
        bar.addWidget(button("Adicionar .exe", None, self.add_exe, "Adiciona um .exe que já esta no container"))
        bar.addWidget(button("Componentes", None, self.winetricks, "Winetricks: DXVK, .NET, Visual C++..."))
        tools = QToolButton()
        tools.setText("Ferramentas ▾")
        tools.setPopupMode(QToolButton.InstantPopup)
        tools.setCursor(Qt.PointingHandCursor)
        m = QMenu(tools)
        for key, (lbl, _a) in core.TOOLS.items():
            act = QAction(lbl, m)
            act.triggered.connect(lambda _=False, k=key: self.tool(k))
            m.addAction(act)
        m.addSeparator()
        a_drive = QAction("Abrir disco C:", m)
        a_drive.triggered.connect(lambda: self.cur() and win.open_path(self.cur().drive_c))
        m.addAction(a_drive)
        tools.setMenu(m)
        bar.addWidget(tools)
        bar.addStretch()
        dl.addLayout(bar)
        bar = QHBoxLayout()
        bar.setSpacing(8)
        bar.addStretch()
        bar.addWidget(button("Encerrar tudo", None, self.kill, "Fecha todos os programas deste container"))
        bar.addWidget(button("Excluir", "danger", self.delete))
        dl.addLayout(bar)
        dl.addWidget(label("Programas", "section"))
        self.grid = QListWidget()
        self.grid.setObjectName("grid")
        self.grid.setViewMode(QListWidget.IconMode)
        self.grid.setIconSize(QSize(56, 56))
        self.grid.setGridSize(QSize(150, 128))
        self.grid.setResizeMode(QListWidget.Adjust)
        self.grid.setMovement(QListWidget.Static)
        self.grid.setWordWrap(True)
        self.grid.setSpacing(6)
        self.grid.setUniformItemSizes(True)
        self.grid.setMinimumHeight(320)
        self.grid.itemActivated.connect(self.launch_item)
        self.grid.setContextMenuPolicy(Qt.CustomContextMenu)
        self.grid.customContextMenuRequested.connect(self.app_menu)
        dl.addWidget(self.grid, 1)
        self.empty_apps = label("Nenhum programa ainda. Clique em Instalar programa e escolha o instalador "
                                "(.exe/.msi). Programas instalados aparecem aqui automaticamente.",
                                "muted", wrap=True)
        dl.addWidget(self.empty_apps)
        dl.addWidget(label("Dica: duplo clique abre o programa · botão direito cria atalho no menu do Zorin",
                           "dim"))
        self.right.addWidget(det)
        body.addWidget(self.right, 1)
        self.lay.addLayout(body, 1)

    # ------------------------------------------------ dados
    def cur(self) -> Container | None:
        it = self.list.currentItem()
        return core.get_container(it.data(Qt.UserRole)) if it else None

    def refresh(self, select: str | None = None):
        keep = select or (self.list.currentItem().data(Qt.UserRole) if self.list.currentItem() else None)
        self.list.blockSignals(True)
        self.list.clear()
        cs = core.list_containers()
        for c in cs:
            it = QListWidgetItem(QIcon(logo_pixmap(22)), c.name)
            it.setData(Qt.UserRole, c.slug)
            f = it.font()
            f.setBold(True)
            it.setFont(f)
            self.list.addItem(it)
            if c.slug == keep:
                self.list.setCurrentItem(it)
        if self.list.currentItem() is None and self.list.count():
            self.list.setCurrentRow(0)
        self.list.blockSignals(False)
        self.show_container()

    def show_container(self):
        c = self.cur()
        if not c:
            self.right.setCurrentIndex(0)
            return
        self.right.setCurrentIndex(1)
        self.c_title.setText(c.name)
        state = "Pronto" if c.initialized else "Não inicializado"
        self.c_meta.setText(f"{'64' if c.arch == 'win64' else '32'} bits  ·  {state}  ·  "
                            f"{'DXVK' if c.meta.get('dxvk') else 'Wined3d'}  ·  {c.path}")
        self.c_meta.setToolTip(str(c.path))
        self.grid.clear()
        apps = c.apps()
        for a in apps:
            if not a.icon:
                icon = QIcon()
            elif a.icon.startswith("/"):
                icon = QIcon(a.icon)
            else:
                icon = QIcon.fromTheme(a.icon)
            if icon.isNull():
                icon = QIcon(str(core.ASSETS / "arasaka-bridge.svg"))
            it = QListWidgetItem(icon, a.name)
            it.setData(Qt.UserRole, a.target)
            it.setData(Qt.UserRole + 1, a.source)
            it.setToolTip(a.target)
            it.setTextAlignment(Qt.AlignHCenter | Qt.AlignTop)
            it.setSizeHint(QSize(138, 116))
            self.grid.addItem(it)
        self.grid.setVisible(bool(apps))
        self.empty_apps.setVisible(not apps)

    def app_of(self, it) -> App | None:
        c = self.cur()
        if not c or not it:
            return None
        t = it.data(Qt.UserRole)
        for a in c.apps():
            if a.target == t:
                return a
        return None

    # ------------------------------------------------ acoes
    def launch_item(self, it):
        c, a = self.cur(), self.app_of(it)
        if c and a:
            self.win.runner.run([core.cmd_launch_app(self.win.cfg, c, a)])

    def app_menu(self, pos):
        it = self.grid.itemAt(pos)
        a = self.app_of(it)
        c = self.cur()
        if not a or not c:
            return
        m = QMenu(self)
        m.addAction("Executar", lambda: self.launch_item(it))
        m.addSeparator()
        m.addAction("Criar atalho no menu", lambda: self.shortcut(c, a, False))
        m.addAction("Criar atalho no menu e na área de trabalho", lambda: self.shortcut(c, a, True))
        m.addAction("Abrir local do arquivo", lambda: self.win.open_path(Path(a.target).parent))
        m.addSeparator()
        m.addAction("Remover da lista", lambda: (c.remove_app(a.target), self.show_container()))
        m.exec(self.grid.viewport().mapToGlobal(pos))

    def shortcut(self, c, a, desktop):
        p = core.create_shortcut(c, a, desktop)
        self.win.console.append(f"   ✓ atalho criado: {p}", "ok")
        self.win.toast(f"Atalho de {a.name} criado no menu")

    def install_program(self):
        c = self.cur()
        if c:
            self.win.pick_and_run(c.slug)

    def add_exe(self):
        c = self.cur()
        if not c:
            return
        start = str(c.drive_c / "Program Files") if (c.drive_c / "Program Files").is_dir() else str(c.drive_c)
        path, _ = QFileDialog.getOpenFileName(self, "Escolha o .exe do programa", start,
                                              "Programas Windows (*.exe *.lnk *.bat)")
        if path:
            c.add_app(App(Path(path).stem, path))
            self.show_container()

    def winetricks(self):
        c = self.cur()
        if not c:
            return
        d = WinetricksDialog(self, c)
        if d.exec() == QDialog.Accepted and d.verbs():
            verbs = d.verbs()
            if "dxvk" in verbs:
                c.meta["dxvk"] = True
                c.save()
            self.win.runner.run([core.cmd_winetricks(self.win.cfg, c, verbs)], lambda ok: self.show_container())

    def tool(self, key):
        c = self.cur()
        if c:
            self.win.runner.run([core.cmd_tool(self.win.cfg, c, key)])

    def kill(self):
        c = self.cur()
        if c:
            self.win.runner.run([core.cmd_kill(self.win.cfg, c)])

    def delete(self):
        c = self.cur()
        if c and self.win.confirm("Excluir container",
                                  f"Excluir o container '{c.name}' e TODOS os programas instalados nele?\n"
                                  f"{c.path}\n\nIsso não pode ser desfeito."):
            self.win.runner.run([core.cmd_kill(self.win.cfg, c)],
                                lambda ok: (core.delete_container(c), self.refresh()))


class SettingsPage(Page):
    def __init__(self, win):
        super().__init__(win, "Configurações", "Preferências do Apps do Windows", f"versão {VERSION}")
        cfg = win.cfg
        box = Panel(radius=8)
        form = QFormLayout(box)
        form.setContentsMargins(22, 20, 22, 20)
        form.setSpacing(14)
        self.wine = QLineEdit(cfg["wine"])
        self.wine.setPlaceholderText("wine")
        self.wine.editingFinished.connect(lambda: self._set("wine", self.wine.text().strip() or "wine"))
        form.addRow(label("Comando do Wine", "muted", bold=True), self.wine)
        self.wt = QLineEdit(cfg["winetricks"])
        self.wt.editingFinished.connect(lambda: self._set("winetricks", self.wt.text().strip() or "winetricks"))
        form.addRow(label("Winetricks", "muted", bold=True), self.wt)
        for key, text in [("fonts_new", "Novos containers já vem com DXVK, fontes, Visual C++ e modo Windows 10"),
                          ("esync", "Ativar esync/fsync (mais desempenho)"),
                          ("hide_wine_debug", "Esconder mensagens de debug do Wine no terminal"),
                          ("show_console", "Mostrar o terminal ao abrir o Apps do Windows")]:
            cb = QCheckBox(text)
            cb.setChecked(bool(cfg[key]))
            cb.toggled.connect(lambda v, k=key: self._set(k, v))
            form.addRow("", cb)
        self.lay.addWidget(box)
        row = QHBoxLayout()
        row.addWidget(button("Pasta dos containers", None, lambda: win.open_path(core.PREFIXES)))
        row.addWidget(button("Pasta de logs", None, lambda: win.open_path(core.LOGS)))
        row.addStretch()
        self.lay.addLayout(row)
        about = Panel(radius=8, fill=BG1)
        al = QVBoxLayout(about)
        al.setContentsMargins(22, 18, 22, 18)
        al.addWidget(label(f"{APP_NAME}  v{VERSION}", None, 18, True))
        al.addWidget(label("Camada de compatibilidade Windows para Zorin OS. Usa Wine, Winetricks, DXVK e "
                           "Vinegar (Roblox Studio). Projeto pessoal.",
                           "muted", wrap=True))
        self.lay.addWidget(about)
        self.lay.addStretch()

    def _set(self, k, v):
        self.win.cfg[k] = v


# ================================================================ janela principal
class MainWindow(QMainWindow):
    def __init__(self, cfg: Config, open_file: str | None = None):
        super().__init__()
        self.cfg = cfg
        self.setWindowTitle(APP_NAME)
        self.setWindowIcon(QIcon(str(core.ASSETS / "arasaka-bridge.svg")))
        self.resize(1280, 860)
        self.setMinimumSize(1020, 680)
        self.runner = Runner(cfg)

        root = QWidget()
        root.setObjectName("root")
        h = QHBoxLayout(root)
        h.setContentsMargins(0, 0, 0, 0)
        h.setSpacing(0)

        side = QFrame()
        side.setObjectName("sidebar")
        side.setFixedWidth(232)
        sl = QVBoxLayout(side)
        sl.setContentsMargins(0, 0, 0, 14)
        sl.setSpacing(2)
        sl.addWidget(SidebarBrand())
        sl.addSpacing(10)
        self.nav = QButtonGroup(self)
        self.stack = QStackedWidget()
        self.pages = {
            "dash": DashboardPage(self),
            "roblox": RobloxPage(self),
            "apps": AppsPage(self),
            "settings": SettingsPage(self),
        }
        for i, (key, text) in enumerate([("dash", "Painel"), ("roblox", "Roblox Studio"),
                                         ("apps", "Aplicativos"), ("settings", "Configurações")]):
            b = QPushButton(text)
            b.setObjectName("nav")
            b.setCheckable(True)
            b.setCursor(Qt.PointingHandCursor)
            b.clicked.connect(lambda _=False, k=key: self.go(k))
            self.nav.addButton(b, i)
            sl.addWidget(b)
            self.stack.addWidget(self.pages[key])
        sl.addStretch()
        self.link = label("Verificando", "muted", 14, True)
        self.link.setContentsMargins(20, 0, 0, 0)
        sl.addWidget(self.link)
        ver = label(f"Versão {VERSION}{'  ·  demonstração' if core.DEMO else ''}", "dim", 14)
        ver.setContentsMargins(20, 0, 0, 0)
        sl.addWidget(ver)
        h.addWidget(side)

        right = QSplitter(Qt.Vertical)
        right.addWidget(self.stack)
        self.console = Console(self.runner)
        right.addWidget(self.console)
        right.setStretchFactor(0, 5)
        right.setStretchFactor(1, 2)
        right.setSizes([700, 150])
        self.splitter = right
        right.setHandleWidth(2)
        h.addWidget(right, 1)
        self.setCentralWidget(root)
        if not cfg["show_console"]:
            self.console.toggle()

        self.toast_lbl = QLabel(self)
        self.toast_lbl.setStyleSheet(toast_style())
        self.toast_lbl.hide()

        self.go("dash")
        self.pages["dash"].refresh()
        if open_file:
            QTimer.singleShot(300, lambda: self.run_file(open_file))

    # ------------------------------------------------ navegacao / util
    def go(self, key: str):
        keys = list(self.pages)
        self.nav.button(keys.index(key)).setChecked(True)
        self.stack.setCurrentWidget(self.pages[key])
        if key != "dash":
            self.pages[key].refresh()

    def set_link_status(self, ok: bool):
        self.link.setObjectName("muted" if ok else "error")
        self.link.setText("Tudo instalado" if ok else "Falta instalar algo")
        self.link.style().unpolish(self.link)
        self.link.style().polish(self.link)

    def toast(self, text: str):
        self.toast_lbl.setText(text)
        self.toast_lbl.adjustSize()
        self.toast_lbl.move(self.width() - self.toast_lbl.width() - 24, 20)
        self.toast_lbl.raise_()
        self.toast_lbl.show()
        QTimer.singleShot(3200, self.toast_lbl.hide)

    def confirm(self, title: str, text: str) -> bool:
        mb = QMessageBox(self)
        mb.setWindowTitle(title)
        mb.setText(text)
        mb.setIcon(QMessageBox.Warning)
        yes = mb.addButton("Confirmar", QMessageBox.AcceptRole)
        yes.setProperty("kind", "danger")
        mb.addButton("Cancelar", QMessageBox.RejectRole)
        mb.exec()
        return mb.clickedButton() is yes

    def open_path(self, p: Path):
        p = Path(p)
        if not p.exists():
            self.toast("Pasta ainda não existe")
            return
        self.runner.run([core.cmd_open_folder(p)])

    # ------------------------------------------------ acoes globais
    def install_dep(self, key: str):
        cmds = core.dep_commands(key)
        if not cmds:
            return
        if key in ("wine", "vulkan", "flatpak") and not core.DEMO:
            self.toast("Digite sua senha na janela que vai abrir")

        def done(ok):
            self.pages["dash"].refresh()
            self.pages["roblox"].refresh()
            self.toast("Instalação concluida" if ok else "A instalação falhou: veja o terminal")
        self.runner.run(cmds, done)

    def open_studio(self):
        ok, _ = core.flatpak_info(core.VINEGAR_ID)
        if not ok:
            self.go("roblox")
            if self.confirm("Roblox Studio", "O Vinegar (que roda o Roblox Studio) ainda não está instalado.\n"
                                             "Instalar agora pelo Flathub?"):
                self.install_dep("vinegar")
            return
        self.runner.run([core.cmd_open_studio()])
        self.toast("Abrindo Roblox Studio...")

    def new_container(self, suggested: str = "", then=None):
        d = NewContainerDialog(self, self.cfg, suggested)
        if d.exec() != QDialog.Accepted:
            return None
        name, arch, verbs = d.values()
        c = core.new_container(name or "Container", arch, "dxvk" in verbs)
        self.go("apps")
        self.pages["apps"].refresh(c.slug)

        def done(ok):
            self.pages["apps"].refresh(c.slug)
            self.toast(f"Container {c.name} pronto" if ok else "Falha ao criar o container")
            if ok and then:
                then(c)
        self.runner.run(core.cmd_init(self.cfg, c, verbs), done)
        return c

    def pick_and_run(self, preselect: str = ""):
        path, _ = QFileDialog.getOpenFileName(self, "Escolha o programa Windows", str(Path.home() / "Downloads"),
                                              "Programas Windows (*.exe *.msi *.bat *.lnk);;Todos (*)")
        if path:
            self.run_file(path, preselect if isinstance(preselect, str) else "")

    def run_file(self, path: str, preselect: str = ""):
        cs = core.list_containers()
        d = RunFileDialog(self, path, cs, preselect or self.cfg["default_container"])
        if d.exec() != QDialog.Accepted:
            return
        slug = d.combo.currentData()
        args = d.args.text().strip()
        add = d.add_to_list.isChecked()

        def go_run(c: Container):
            self.cfg["default_container"] = c.slug
            if add:
                c.add_app(App(Path(path).stem, path, args))
            self.go("apps")
            self.pages["apps"].refresh(c.slug)
            self.runner.run([core.cmd_run_file(self.cfg, c, path, args)])

        if slug == RunFileDialog.NEW:
            self.new_container(Path(path).stem.split("_")[0].split("-")[0][:24], go_run)
        else:
            c = core.get_container(slug)
            if c and not c.initialized:
                self.runner.run(core.cmd_init(self.cfg, c, []), lambda ok: ok and go_run(c))
            elif c:
                go_run(c)


def main(argv: list[str] | None = None):
    argv = list(sys.argv if argv is None else argv)
    QApplication.setApplicationName(core.APP_ID)          # WM_CLASS = arasaka-bridge
    QApplication.setApplicationDisplayName(APP_NAME)
    QApplication.setDesktopFileName(core.APP_ID)           # app_id no Wayland
    app = QApplication(argv)
    load_fonts()
    app.setStyleSheet(stylesheet())
    app.setWindowIcon(QIcon(str(core.ASSETS / "arasaka-bridge.svg")))
    open_file = next((a for a in argv[1:] if not a.startswith("-") and core.is_windows_file(a)), None)
    win = MainWindow(Config(), open_file)
    # rodapé, movimento e abertura; sem a abertura nas prévias
    fx.install(win, name=APP_NAME, icon=core.ASSETS / "arasaka-bridge.svg", boot=not any(a.startswith("--screenshot=") for a in argv))
    win.show()
    QTimer.singleShot(0, lambda: win.splitter.setSizes([int(win.height() * 0.8), int(win.height() * 0.2)]))
    shot = next((a.split("=", 1)[1] for a in argv if a.startswith("--screenshot=")), None)
    if shot:  # usado para gerar previas: --screenshot=arquivo.png[,pagina]
        path, _, page = shot.partition(",")

        def grab():
            win.grab().save(path)
            app.quit()
        if page:
            QTimer.singleShot(200, lambda: win.go(page))
        QTimer.singleShot(2600, grab)
    return app.exec()

# -*- coding: utf-8 -*-
"""桌面便签 - 任务清单

功能：
  - 上边缘收纳（完全隐藏，鼠标碰顶部拉下来）
  - 托盘图标（可开关），关闭窗口时缩到托盘
  - 开机自启动（可开关）
  - 设置面板
  - 数据本地保存
"""
import json
import os
import sys
import time
import math
import ctypes
import threading
import calendar as _cal
import datetime
import tkinter as tk
from tkinter import font as tkfont

try:
    import pystray
    from PIL import Image
    HAS_TRAY = True
except Exception:
    HAS_TRAY = False

# ---------- 路径 ----------
if getattr(sys, "frozen", False):
    BASE = os.path.dirname(sys.executable)
else:
    BASE = os.path.dirname(os.path.abspath(__file__))
DATA = os.path.join(BASE, "tasks.json")
HABITS = os.path.join(BASE, "habits.json")
SETTINGS = os.path.join(BASE, "settings.json")
ICON = os.path.join(BASE, "note.ico")
SHOW_FLAG = os.path.join(BASE, "_show.flag")

REMIND_HOUR = 20      # 每天晚上 8 点提醒打卡

APP_NAME = "DesktopNote"
RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
MUTEX_NAME = "Local\\DSH_DesktopNote"

# ---------- 配色 ----------
BG = "#fbf6ea"
HEAD = "#f4ecd8"
CARD = "#ffffff"
LINE = "#e8dfca"
FG = "#33312c"
MUTED = "#9a948a"
ACCENT = "#d98e2b"
DONE_GREEN = "#2e9e57"
DONE_TEXT = "#b3ada2"

FONT = "Microsoft YaHei UI"
SYMBOL = "Segoe UI Symbol"
WEEK = ["周一", "周二", "周三", "周四", "周五", "周六", "周日"]

WIDTH = 400
MIN_H = 430
DEFAULT_H = 620

EDGE_SNAP = 8
EDGE_STRIP = 0     # 0 = 完全隐藏
HIDE_DELAY = 450   # 鼠标离开后多久开始收纳（毫秒）
TYPO_GUARD = 2500  # 刚打完字这段时间内不收纳

STEP = 40          # 动画每帧移动像素
FRAME_MS = 8       # 动画帧间隔
POLL_MS = 90       # 鼠标位置检测间隔


class RECT(ctypes.Structure):
    _fields_ = [("left", ctypes.c_long), ("top", ctypes.c_long),
                ("right", ctypes.c_long), ("bottom", ctypes.c_long)]


def outer_rect(hwnd):
    """实时读取窗口外框（含标题栏）。返回 (x, y, 宽, 高) 或 None"""
    if not hwnd:
        return None
    try:
        r = RECT()
        if ctypes.windll.user32.GetWindowRect(hwnd, ctypes.byref(r)):
            return r.left, r.top, r.right - r.left, r.bottom - r.top
    except Exception:
        pass
    return None


def foreground_fullscreen(own_hwnd):
    """前台窗口是不是全屏应用（连任务栏都被盖住，且不是最大化）"""
    try:
        u = ctypes.windll.user32
        fg = u.GetForegroundWindow()
        if not fg or fg == own_hwnd:
            return False

        # 最大化的窗口不算全屏（任务栏自动隐藏时它也会盖满屏幕）
        style = u.GetWindowLongW(fg, -16) & 0xFFFFFFFF   # GWL_STYLE
        WS_MAXIMIZE = 0x01000000
        if style & WS_MAXIMIZE:
            return False

        # 工具窗口 / 透明覆盖层 / 置顶的播放器层都不算"全屏应用"
        # （音乐、视频播放器经常挂一个铺满屏幕的辅助窗口，会一直挡在前面）
        ex = u.GetWindowLongW(fg, -20) & 0xFFFFFFFF      # GWL_EXSTYLE
        WS_EX_TOOLWINDOW = 0x00000080
        WS_EX_NOREDIRECTIONBITMAP = 0x00200000
        WS_EX_TOPMOST = 0x00000008
        if ex & (WS_EX_TOOLWINDOW | WS_EX_NOREDIRECTIONBITMAP | WS_EX_TOPMOST):
            return False

        if not u.IsWindowVisible(fg):
            return False

        r = RECT()
        if not u.GetWindowRect(fg, ctypes.byref(r)):
            return False

        sw = u.GetSystemMetrics(0)
        sh = u.GetSystemMetrics(1)

        # 全屏：上下左右都盖到屏幕外沿，连任务栏那条也算在内
        return (r.left <= 2 and r.top <= 2 and
                r.right >= sw - 2 and r.bottom >= sh - 2)
    except Exception:
        return False


def today():
    return datetime.date.today()


def now_stamp():
    return datetime.datetime.now().strftime("%Y-%m-%d %H:%M")


def fmt_when(item):
    """永远显示绝对的创建时间，不随日子推移变形"""
    s = item.get("created")
    if s:
        try:
            dt = datetime.datetime.strptime(s, "%Y-%m-%d %H:%M")
            if dt.year == today().year:
                return dt.strftime("%m-%d %H:%M")
            return dt.strftime("%Y-%m-%d %H:%M")
        except Exception:
            pass
    d = item.get("date")
    if d:
        try:
            dt = datetime.date.fromisoformat(d)
            if dt.year == today().year:
                return dt.strftime("%m-%d")
            return dt.strftime("%Y-%m-%d")
        except Exception:
            pass
    return ""


def fmt_friendly(d):
    t = today()
    if d == t:
        return "今天"
    if d == t - datetime.timedelta(days=1):
        return "昨天"
    if d == t - datetime.timedelta(days=2):
        return "前天"
    return d.strftime("%m-%d")


class TodoApp:
    def __init__(self, root):
        self.root = root
        self.tasks = self.load()
        self.habits = self.load_habits()
        self.day_win = None
        self.view = "tasks"          # tasks / habits
        self.settings = self.load_settings()

        h = int(self.settings.get("height", DEFAULT_H))
        h = max(MIN_H, min(h, root.winfo_screenheight() - 120))

        root.title("桌面便签")
        root.geometry("%dx%d" % (WIDTH, h))
        root.resizable(False, False)
        root.configure(bg=BG)
        root.protocol("WM_DELETE_WINDOW", self.on_close)

        self.dock = None
        self.hidden = False
        self.animating = False
        self.hide_job = None
        self.resize_start = None
        self.last_key = 0
        self.in_tray = False
        self.tray = None
        self.tray_thread = None
        self.settings_win = None
        self.pending = None

        # ---------- 顶部 ----------
        head = tk.Frame(root, bg=HEAD)
        head.pack(fill="x")

        self.gear = tk.Label(head, text="\u2699", bg=HEAD, fg=MUTED,
                             font=(SYMBOL, 12), cursor="hand2")
        self.gear.pack(side="left", padx=(10, 0), pady=8)
        self.gear.bind("<Button-1>", lambda e: self.open_settings())

        self.date_lbl = tk.Label(head, text="", bg=HEAD, fg=FG, font=(FONT, 10, "bold"))
        self.date_lbl.pack(side="left", padx=(8, 0), pady=8)
        self.week_lbl = tk.Label(head, text="", bg=HEAD, fg=MUTED, font=(FONT, 9))
        self.week_lbl.pack(side="right", padx=14)

        for w in (head, self.date_lbl, self.week_lbl):
            w.bind("<Double-Button-1>", self.dock_top)

        # ---------- 标签页 ----------
        tabs = tk.Frame(root, bg=BG)
        tabs.pack(fill="x", padx=12, pady=(8, 0))

        self.tab_tasks = tk.Label(tabs, text="今日任务", bg=BG, fg=MUTED,
                                  font=(FONT, 10, "bold"), cursor="hand2",
                                  padx=10, pady=4)
        self.tab_tasks.pack(side="left")
        self.tab_tasks.bind("<Button-1>", lambda e: self.switch_view("tasks"))

        self.tab_habits = tk.Label(tabs, text="长期任务", bg=BG, fg=MUTED,
                                   font=(FONT, 10), cursor="hand2",
                                   padx=10, pady=4)
        self.tab_habits.pack(side="left", padx=(2, 0))
        self.tab_habits.bind("<Button-1>", lambda e: self.switch_view("habits"))

        # ---------- 底部 ----------
        self.grip = tk.Frame(root, bg=LINE, height=9, cursor="sb_v_double_arrow")
        self.grip.pack(side="bottom", fill="x")
        self.grip.pack_propagate(False)
        self.grip.bind("<ButtonPress-1>", self.resize_begin)
        self.grip.bind("<B1-Motion>", self.resize_move)
        self.grip.bind("<ButtonRelease-1>", self.resize_end)

        bottom = tk.Frame(root, bg=HEAD)
        bottom.pack(side="bottom", fill="x")
        self.clear_btn = tk.Button(
            bottom, text="清除已完成", command=self.clear_done, bg=HEAD, fg=MUTED,
            relief="flat", font=(FONT, 9), activebackground=LINE,
            activeforeground=FG, cursor="hand2",
        )
        self.clear_btn.pack(side="left", padx=8, pady=8)
        self.count_lbl = tk.Label(bottom, text="", bg=HEAD, fg=MUTED, font=(FONT, 9))
        self.count_lbl.pack(side="right", padx=12)

        # ---------- 日历 ----------
        self.cal_frame = tk.Frame(root, bg=BG)
        self.cal_frame.pack(side="bottom", fill="x", padx=10, pady=(2, 4))

        # ---------- 输入区 ----------
        top = tk.Frame(root, bg=BG)
        top.pack(fill="x", padx=12, pady=(10, 6))

        self.entry = tk.Entry(
            top, bg=CARD, fg=FG, insertbackground=FG, relief="flat",
            font=(FONT, 10), highlightthickness=1,
            highlightbackground=LINE, highlightcolor=ACCENT,
        )
        self.entry.pack(side="left", fill="x", expand=True, ipady=6, padx=(0, 6))
        self.entry.bind("<Return>", self.on_submit)
        self.entry.bind("<Escape>", lambda e: self.entry.delete(0, "end"))
        self.entry.bind("<Key>", self.on_key)

        tk.Button(
            top, text="+", command=self.on_submit, bg=ACCENT, fg="#ffffff",
            relief="flat", width=3, font=(FONT, 11, "bold"),
            activebackground="#e8a444", activeforeground="#ffffff", cursor="hand2",
        ).pack(side="right")

        # ---------- 列表 ----------
        self.list_frame = tk.Frame(root, bg=BG)
        self.list_frame.pack(fill="both", expand=True, padx=12, pady=4)

        self.entry.focus_set()
        self.render()
        self.tick()

        root.bind("<ButtonRelease-1>", self.on_release, add="+")
        root.bind("<Button-1>", self.on_click, add="+")

        # 托盘
        if HAS_TRAY and self.settings.get("tray", True):
            self.start_tray()

        # 托盘开启时：不进任务栏
        self.root.after(300, self.apply_taskbar_visibility)

        # 如果开着自启，顺手把注册表命令纠正成当前程序的真实路径
        if self.autostart_enabled():
            self.set_autostart(True)

        self.watch()
        self.check_reminder()

    # ================= 托盘 =================
    def tray_image(self):
        try:
            return Image.open(ICON)
        except Exception:
            img = Image.new("RGB", (64, 64), "#fbf6ea")
            return img

    def start_tray(self):
        if not HAS_TRAY or self.tray:
            return
        menu = pystray.Menu(
            pystray.MenuItem("显示 / 隐藏", lambda i, it: self.post("toggle")),
            pystray.MenuItem("设置", lambda i, it: self.post("settings")),
            pystray.MenuItem("退出", lambda i, it: self.post("quit")),
        )
        self.tray = pystray.Icon(APP_NAME, self.tray_image(), "桌面便签", menu)
        self.tray_thread = threading.Thread(target=self.tray.run, daemon=True)
        self.tray_thread.start()

    def stop_tray(self):
        if self.tray:
            try:
                self.tray.stop()
            except Exception:
                pass
            self.tray = None

    def post(self, action):
        """托盘线程 → 主线程"""
        self.pending = action

    def hide_to_tray(self):
        self.in_tray = True
        self.root.withdraw()

    def apply_taskbar_visibility(self):
        """托盘开启时把窗口设成工具窗口 → 任务栏里不再出现"""
        try:
            u = ctypes.windll.user32
            h = self.hwnd()
            GWL_EXSTYLE = -20
            WS_EX_TOOLWINDOW = 0x00000080
            WS_EX_APPWINDOW = 0x00040000

            ex = u.GetWindowLongW(h, GWL_EXSTYLE) & 0xFFFFFFFF
            tray_on = bool(self.tray) and bool(self.settings.get("tray", True))
            if tray_on:
                ex = (ex | WS_EX_TOOLWINDOW) & ~WS_EX_APPWINDOW
            else:
                ex = (ex | WS_EX_APPWINDOW) & ~WS_EX_TOOLWINDOW

            val = ex if ex < 0x80000000 else ex - 0x100000000
            u.SetWindowLongW(h, GWL_EXSTYLE, val)
            # SWP_NOSIZE | SWP_NOMOVE | SWP_NOZORDER | SWP_NOACTIVATE | SWP_FRAMECHANGED
            u.SetWindowPos(h, None, 0, 0, 0, 0, 0x0001 | 0x0002 | 0x0004 | 0x0010 | 0x0020)
        except Exception:
            pass

    def show_from_tray(self):
        self.in_tray = False
        # 从托盘恢复时，先摆到"展开"位置，避免它停在屏幕外
        try:
            if self.dock:
                vx, vy = self.visible_pos()
                self.move_to(vx, vy)
                self.hidden = False
        except Exception:
            pass
        self.root.deiconify()
        self.apply_taskbar_visibility()
        self.root.lift()
        try:
            self.root.focus_force()
        except Exception:
            pass

    # ================= 窗口关闭 =================
    def on_close(self):
        if HAS_TRAY and self.tray and self.settings.get("tray", True):
            self.hide_to_tray()
        else:
            self.quit_app()

    def quit_app(self):
        self.stop_tray()
        try:
            self.root.destroy()
        except Exception:
            pass

    # ================= 设置面板 =================
    def open_settings(self):
        if self.settings_win and self.settings_win.winfo_exists():
            self.settings_win.lift()
            self.settings_win.focus_force()
            return
        w = tk.Toplevel(self.root)
        self.settings_win = w
        w.title("设置")
        w.configure(bg=BG)
        w.resizable(False, False)
        w.geometry("300x230+%d+%d" % (self.root.winfo_x() + 40, self.root.winfo_y() + 60))
        w.attributes("-topmost", True)

        tk.Label(w, text="设置", bg=BG, fg=FG, font=(FONT, 11, "bold")).pack(
            anchor="w", padx=16, pady=(14, 8))

        self.var_tray = tk.BooleanVar(value=bool(self.settings.get("tray", True)))
        self.var_auto = tk.BooleanVar(value=self.autostart_enabled())

        cb1 = tk.Checkbutton(
            w, text="显示托盘图标（关闭窗口时缩到托盘）", variable=self.var_tray,
            bg=BG, fg=FG, activebackground=BG, selectcolor=CARD,
            font=(FONT, 9), anchor="w", command=self.apply_tray_setting)
        cb1.pack(fill="x", padx=14, pady=4)

        cb2 = tk.Checkbutton(
            w, text="开机自动启动", variable=self.var_auto,
            bg=BG, fg=FG, activebackground=BG, selectcolor=CARD,
            font=(FONT, 9), anchor="w", command=self.apply_auto_setting)
        cb2.pack(fill="x", padx=14, pady=4)

        tk.Label(w, text="提示：托盘图标关闭时，点右上角 ×  会直接退出程序。",
                 bg=BG, fg=MUTED, font=(FONT, 8), wraplength=260,
                 justify="left").pack(anchor="w", padx=16, pady=(10, 4))

        tk.Button(w, text="关闭", command=w.destroy, bg=CARD, fg=FG,
                  relief="flat", font=(FONT, 9), cursor="hand2",
                  activebackground=LINE).pack(pady=10, ipadx=12)

    def apply_tray_setting(self):
        on = bool(self.var_tray.get())
        self.settings["tray"] = on
        self.save_settings()
        if on:
            self.start_tray()
        else:
            self.stop_tray()
        self.apply_taskbar_visibility()

    def apply_auto_setting(self):
        on = bool(self.var_auto.get())
        self.settings["autostart"] = on
        self.save_settings()
        self.set_autostart(on)

    # ================= 开机自启 =================
    def autostart_enabled(self):
        try:
            import winreg
            k = winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY)
            winreg.QueryValueEx(k, APP_NAME)
            return True
        except OSError:
            return False
        except Exception:
            return False

    def set_autostart(self, enable):
        try:
            import winreg
            k = winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_SET_VALUE)
            if enable:
                winreg.SetValueEx(k, APP_NAME, 0, winreg.REG_SZ, self.startup_cmd())
            else:
                try:
                    winreg.DeleteValue(k, APP_NAME)
                except OSError:
                    pass
        except Exception:
            pass

    def startup_cmd(self):
        if getattr(sys, "frozen", False):
            return '"%s"' % sys.executable
        pyw = sys.executable.replace("python.exe", "pythonw.exe")
        script = os.path.abspath(__file__)
        return '"%s" "%s"' % (pyw, script)

    # ================= 上下拖动高度 =================
    def resize_begin(self, event):
        self.resize_start = (event.y_root, self.root.winfo_height())

    def resize_move(self, event):
        if not self.resize_start:
            return
        y0, h0 = self.resize_start
        new_h = h0 + (event.y_root - y0)
        max_h = self.root.winfo_screenheight() - 120
        new_h = max(MIN_H, min(new_h, max_h))
        self.root.geometry("%dx%d+%d+%d" % (WIDTH, new_h,
                                            self.root.winfo_x(), self.root.winfo_y()))

    def resize_end(self, event):
        self.resize_start = None
        self.settings["height"] = self.root.winfo_height()
        self.save_settings()

    # ================= 位置计算（全部自适应） =================
    def hwnd(self):
        try:
            rid = self.root.winfo_id()
            p = ctypes.windll.user32.GetParent(rid)
            return p or rid
        except Exception:
            return 0

    def outer_size(self):
        """外框宽高；读不到就用客户区尺寸兜底"""
        r = outer_rect(self.hwnd())
        w, h = self.root.winfo_width(), self.root.winfo_height()
        if r:
            return r[2], r[3]
        return w, h

    def visible_pos(self):
        x, y = self.root.winfo_x(), self.root.winfo_y()
        ow, _ = self.outer_size()
        sw = self.root.winfo_screenwidth()
        if self.dock == "left":
            return 0, y
        if self.dock == "right":
            return sw - ow, y
        if self.dock == "top":
            return x, 0
        return x, y

    def hidden_pos(self):
        x, y = self.root.winfo_x(), self.root.winfo_y()
        ow, oh = self.outer_size()
        sw = self.root.winfo_screenwidth()
        if self.dock == "left":
            return -(ow - EDGE_STRIP), y
        if self.dock == "right":
            return sw - EDGE_STRIP, y
        if self.dock == "top":
            return x, -(oh - EDGE_STRIP)
        return x, y

    # ================= 事件 =================
    def on_key(self, event=None):
        self.last_key = time.time() * 1000

    def on_click(self, event=None):
        self.root.after(15, self._refocus)

    def _refocus(self):
        try:
            self.entry.focus_set()
        except Exception:
            pass

    def dock_top(self, event=None):
        self.dock = "top"
        self.move_to(self.root.winfo_x(), 0)

    def on_release(self, event=None):
        if self.animating or self.hidden or self.resize_start:
            return
        try:
            if self.root.state() == "zoomed":
                self.root.state("normal")
        except Exception:
            pass
        self.update_dock()

    def update_dock(self):
        if self.hidden or self.animating or self.resize_start or self.in_tray:
            return
        x, y = self.root.winfo_x(), self.root.winfo_y()
        ow, _ = self.outer_size()
        sw = self.root.winfo_screenwidth()
        if y <= EDGE_SNAP:
            self.dock = "top"
        elif x <= EDGE_SNAP:
            self.dock = "left"
        elif x + ow >= sw - EDGE_SNAP:
            self.dock = "right"
        else:
            self.dock = None

    # ================= 动画 =================
    def raise_above(self):
        """临时提到最前：能盖住其他最大化的窗口，但不保持置顶"""
        try:
            self.root.attributes("-topmost", True)
            self.root.attributes("-topmost", False)
            self.root.lift()
        except Exception:
            try:
                self.root.lift()
            except Exception:
                pass

    def move_to(self, x, y, norepaint=False):
        """直接移动窗口：比 Tk 的 geometry() 快很多（不触发界面重排）"""
        try:
            u = ctypes.windll.user32
            flags = 0x0001 | 0x0004 | 0x0010   # NOSIZE | NOZORDER | NOACTIVATE
            if norepaint:
                flags |= 0x0008               # NOREDRAW：动画途中不重绘
            if u.SetWindowPos(self.hwnd(), None, int(x), int(y), 0, 0, flags):
                return True
        except Exception:
            pass
        try:
            self.root.geometry("+%d+%d" % (x, y))
            return True
        except Exception:
            return False

    def repaint(self):
        """动画结束后刷新一次"""
        try:
            u = ctypes.windll.user32
            # RDW_INVALIDATE | RDW_UPDATENOW | RDW_ALLCHILDREN | RDW_FRAME
            u.RedrawWindow(self.hwnd(), None, None, 0x0001 | 0x0100 | 0x0080 | 0x0400)
        except Exception:
            pass

    def slide_to(self, tx, ty, hide=None):
        if self.animating:
            return
        self.animating = True
        self.anim_start = time.time()
        cx, cy = self.root.winfo_x(), self.root.winfo_y()

        # 固定帧数：不管距离多远都是 7 帧，避免窗口大时移动太慢
        frames = 7
        dx, dy = tx - cx, ty - cy
        sx = 0 if dx == 0 else (int(math.ceil(abs(dx) / frames)) * (1 if dx > 0 else -1))
        sy = 0 if dy == 0 else (int(math.ceil(abs(dy) / frames)) * (1 if dy > 0 else -1))

        def finish():
            try:
                self.move_to(tx, ty)
                self.root.update_idletasks()
                self.move_to(tx, ty)
            except Exception:
                pass
            self.repaint()
            self.animating = False
            if hide is None:
                self.hidden = (tx, ty) != self.visible_pos()
            else:
                self.hidden = bool(hide)
            if not self.hidden:
                self.raise_above()

        def anim():
            try:
                nonlocal cx, cy
                done_x = (tx == cx) if sx == 0 else (abs(tx - cx) <= abs(sx))
                done_y = (ty == cy) if sy == 0 else (abs(ty - cy) <= abs(sy))
                if done_x and done_y:
                    finish()
                    return
                if not done_x:
                    cx += sx
                if not done_y:
                    cy += sy
                self.move_to(cx, cy, norepaint=True)
                self.root.after(FRAME_MS, anim)
            except Exception:
                finish()

        anim()

    def schedule_hide(self):
        if self.hide_job or self.hidden or not self.dock or self.resize_start:
            return
        self.hide_job = self.root.after(HIDE_DELAY, self.do_hide)

    def cancel_hide(self):
        if self.hide_job:
            try:
                self.root.after_cancel(self.hide_job)
            except Exception:
                pass
            self.hide_job = None

    def do_hide(self):
        self.hide_job = None
        if time.time() * 1000 - self.last_key < TYPO_GUARD:
            return
        if self.dock and not self.hidden and not self.animating:
            hx, hy = self.hidden_pos()
            self.slide_to(hx, hy, hide=True)

    # ================= 主循环 =================
    def watch(self):
        try:
            # 动画卡住的兜底（正常情况下 1 秒内必然结束）
            if self.animating and time.time() - getattr(self, "anim_start", 0) > 1.2:
                self.animating = False
                if self.dock:
                    self.hidden = self.root.winfo_y() != self.visible_pos()[1]
            # 处理托盘/重复启动的请求
            if self.pending:
                act, self.pending = self.pending, None
                if act == "toggle":
                    if self.in_tray:
                        self.show_from_tray()
                    else:
                        self.hide_to_tray()
                elif act == "settings":
                    self.show_from_tray()
                    self.open_settings()
                elif act == "quit":
                    self.quit_app()
                    return
                elif act == "show":
                    self.show_from_tray()

            if os.path.exists(SHOW_FLAG):
                try:
                    os.remove(SHOW_FLAG)
                except Exception:
                    pass
                self.show_from_tray()

            if not self.in_tray:
                self.update_dock()

                if self.dock and not self.animating and not self.resize_start:
                    px = self.root.winfo_pointerx()
                    py = self.root.winfo_pointery()
                    sw = self.root.winfo_screenwidth()
                    x, y = self.root.winfo_x(), self.root.winfo_y()
                    ow, oh = self.outer_size()

                    if self.hidden:
                        if self.dock == "top":
                            in_zone = py <= EDGE_STRIP + 12 and (x <= px <= x + ow)
                        elif self.dock == "left":
                            in_zone = px <= EDGE_STRIP + 12 and (y <= py <= y + oh)
                        else:
                            in_zone = px >= sw - EDGE_STRIP - 12 and (y <= py <= y + oh)
                        if in_zone and not foreground_fullscreen(self.hwnd()):
                            if not self.animating and self.hidden:
                                self.raise_above()
                                vx, vy = self.visible_pos()
                                self.slide_to(vx, vy, hide=False)
                    else:
                        inside = (x <= px <= x + ow) and (y <= py <= y + oh)
                        if inside:
                            self.cancel_hide()
                        else:
                            self.schedule_hide()
            else:
                # 托盘状态：鼠标碰边缘也能把它叫出来，不必去点托盘图标
                if self.dock:
                    px = self.root.winfo_pointerx()
                    py = self.root.winfo_pointery()
                    sw = self.root.winfo_screenwidth()
                    x, y = self.root.winfo_x(), self.root.winfo_y()
                    ow, oh = self.outer_size()
                    if self.dock == "top":
                        in_zone = py <= EDGE_STRIP + 12 and (x <= px <= x + ow)
                    elif self.dock == "left":
                        in_zone = px <= EDGE_STRIP + 12 and (y <= py <= y + oh)
                    else:
                        in_zone = px >= sw - EDGE_STRIP - 12 and (y <= py <= y + oh)
                    if in_zone and not foreground_fullscreen(self.hwnd()):
                        self.show_from_tray()
                        self.raise_above()
        except Exception:
            pass
        self.root.after(POLL_MS, self.watch)

    # ================= 日期 =================
    def tick(self):
        t = today()
        self.date_lbl.config(text=t.strftime("%Y-%m-%d"))
        self.week_lbl.config(text=WEEK[t.weekday()])
        self.root.after(60000, self.tick)

    # ================= 数据 =================
    def load(self):
        try:
            with open(DATA, "r", encoding="utf-8") as f:
                data = json.load(f)
            out = []
            for t in data:
                if not isinstance(t, dict) or "text" not in t:
                    continue
                if "date" not in t:
                    t["date"] = today().isoformat()
                out.append(t)
            return out
        except Exception:
            return []

    def save(self):
        try:
            with open(DATA, "w", encoding="utf-8") as f:
                json.dump(self.tasks, f, ensure_ascii=False, indent=2)
        except Exception:
            pass

    def load_settings(self):
        try:
            with open(SETTINGS, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            return {}

    def save_settings(self):
        try:
            with open(SETTINGS, "w", encoding="utf-8") as f:
                json.dump(self.settings, f, ensure_ascii=False, indent=2)
        except Exception:
            pass

    # ================= 操作 =================
    def add_task(self, event=None):
        text = self.entry.get().strip()
        if not text:
            return
        self.tasks.append({"text": text, "done": False, "date": today().isoformat(),
                             "created": now_stamp()})
        self.entry.delete(0, "end")
        self.save()
        self.render()

    def toggle(self, idx):
        self.tasks[idx]["done"] = not self.tasks[idx]["done"]
        self.save()
        self.render()

    def delete(self, idx):
        if 0 <= idx < len(self.tasks):
            del self.tasks[idx]
            self.save()
            self.render()

    def clear_done(self):
        self.tasks = [t for t in self.tasks if not t["done"]]
        self.save()
        self.render()

    # ================= 标签页 =================
    def switch_view(self, v):
        self.view = v
        if v == "habits":
            self.entry.configure(highlightcolor=ACCENT)
            self.entry.delete(0, "end")
        self.update_tabs()
        self.render()

    def update_tabs(self):
        try:
            if self.view == "tasks":
                self.tab_tasks.configure(fg=FG, font=(FONT, 10, "bold"))
                self.tab_habits.configure(fg=MUTED, font=(FONT, 10))
            else:
                self.tab_habits.configure(fg=FG, font=(FONT, 10, "bold"))
                self.tab_tasks.configure(fg=MUTED, font=(FONT, 10))
        except Exception:
            pass

    def on_submit(self, event=None):
        if self.view == "habits":
            self.add_habit()
        else:
            self.add_task()

    # ================= 长期任务 =================
    def load_habits(self):
        try:
            with open(HABITS, "r", encoding="utf-8") as f:
                data = json.load(f)
            out = []
            for h in data:
                if not isinstance(h, dict) or "text" not in h:
                    continue
                if not isinstance(h.get("records"), list):
                    h["records"] = []
                out.append(h)
            return out
        except Exception:
            return []

    def save_habits(self):
        try:
            with open(HABITS, "w", encoding="utf-8") as f:
                json.dump(self.habits, f, ensure_ascii=False, indent=2)
        except Exception:
            pass

    def add_habit(self):
        text = self.entry.get().strip()
        if not text:
            return
        self.habits.append({"text": text, "records": [], "created": now_stamp()})
        self.entry.delete(0, "end")
        self.save_habits()
        self.render()

    def habit_done_today(self, h):
        return today().isoformat() in h.get("records", [])

    def habit_streak(self, h):
        recs = set(h.get("records", []))
        d = today()
        if d.isoformat() not in recs:
            d -= datetime.timedelta(days=1)
        n = 0
        while d.isoformat() in recs:
            n += 1
            d -= datetime.timedelta(days=1)
        return n

    def toggle_habit(self, idx):
        h = self.habits[idx]
        t = today().isoformat()
        recs = h.setdefault("records", [])
        if t in recs:
            recs.remove(t)
        else:
            recs.append(t)
            recs.sort()
        self.save_habits()
        self.render()

    def delete_habit(self, idx):
        if 0 <= idx < len(self.habits):
            del self.habits[idx]
            self.save_habits()
            self.render()
    # ================= 编辑 =================
    def edit_item(self, kind, idx):
        """右键 → 弹小窗编辑文字"""
        if kind == "task":
            if not (0 <= idx < len(self.tasks)):
                return
            cur = self.tasks[idx].get("text", "")
            title = "编辑任务"
        else:
            if not (0 <= idx < len(self.habits)):
                return
            cur = self.habits[idx].get("text", "")
            title = "编辑长期任务"

        win = tk.Toplevel(self.root)
        win.title(title)
        win.configure(bg=CARD)
        win.resizable(False, False)
        win.attributes("-topmost", True)

        tk.Label(win, text=title, bg=CARD, fg=MUTED, font=(FONT, 8)).pack(anchor="w", padx=12, pady=(10, 4))

        ent = tk.Entry(win, bg=CARD, fg=FG, insertbackground=FG, relief="flat",
                       font=(FONT, 10), highlightthickness=1,
                       highlightbackground=LINE, highlightcolor=ACCENT, width=30)
        ent.pack(padx=12, pady=(0, 8), ipady=5, fill="x")
        ent.insert(0, cur)
        ent.select_range(0, "end")
        ent.focus_set()

        row = tk.Frame(win, bg=CARD)
        row.pack(fill="x", padx=12, pady=(0, 10))

        def do_save(event=None):
            text = ent.get().strip()
            if text:
                if kind == "task":
                    self.tasks[idx]["text"] = text
                    self.save()
                else:
                    self.habits[idx]["text"] = text
                    self.save_habits()
                win.destroy()
                self.render()

        def do_cancel(event=None):
            win.destroy()
            try:
                self.root.focus_set()
            except Exception:
                pass

        tk.Button(row, text="保存", command=do_save, bg=ACCENT, fg="#ffffff",
                  relief="flat", font=(FONT, 9), activebackground="#e8a444",
                  activeforeground="#ffffff", cursor="hand2", width=8).pack(side="right")
        tk.Button(row, text="取消", command=do_cancel, bg=HEAD, fg=MUTED,
                  relief="flat", font=(FONT, 9), activebackground=LINE,
                  activeforeground=FG, cursor="hand2", width=6).pack(side="right", padx=(0, 6))

        ent.bind("<Return>", do_save)
        ent.bind("<Escape>", do_cancel)
        win.bind("<Escape>", do_cancel)

        # 贴在窗口上方居中
        win.update_idletasks()
        w = max(320, win.winfo_reqwidth())
        h = win.winfo_reqheight()
        rx = self.root.winfo_rootx()
        ry = self.root.winfo_rooty()
        rw = self.root.winfo_width()
        px = rx + max(0, (rw - w) // 2)
        py = ry + 80
        sw = self.root.winfo_screenwidth()
        sh = self.root.winfo_screenheight()
        px = max(4, min(px, sw - w - 4))
        py = max(4, min(py, sh - h - 40))
        win.geometry("%dx%d+%d+%d" % (w, h, px, py))
        try:
            win.grab_set()
        except Exception:
            pass

    # ================= 打卡提醒 =================
    def check_reminder(self):
        try:
            now = datetime.datetime.now()
            tkey = now.date().isoformat()
            if now.hour >= REMIND_HOUR and self.settings.get("last_remind") != tkey:
                pending = [h for h in self.habits if not self.habit_done_today(h)]
                if pending:
                    self.settings["last_remind"] = tkey
                    self.save_settings()
                    self.notify("该打卡了",
                                "还有 %d 个长期任务没打卡" % len(pending))
        except Exception:
            pass
        self.root.after(60000, self.check_reminder)

    def notify(self, title, msg):
        # 托盘气泡优先；没有托盘就弹窗 + 叫出窗口
        try:
            if self.tray:
                self.tray.notify(msg, title)
                return
        except Exception:
            pass
        try:
            self.show_from_tray()
            self.raise_above()
        except Exception:
            pass

    # ================= 打卡日历（长期任务专用） =================
    def habit_created_date(self, h):
        s = h.get("created")
        if s:
            try:
                return datetime.date.fromisoformat(s[:10])
            except Exception:
                pass
        recs = h.get("records") or []
        if recs:
            try:
                return datetime.date.fromisoformat(min(recs))
            except Exception:
                pass
        return today()

    def habit_day_stat(self, dt):
        """那天已经存在的习惯里，有几个打了卡"""
        existing = [h for h in self.habits if self.habit_created_date(h) <= dt]
        if not existing:
            return 0, 0
        done = sum(1 for h in existing if dt.isoformat() in (h.get("records") or []))
        return len(existing), done

    def day_items(self, dt):
        items = []
        for h in self.habits:
            if self.habit_created_date(h) <= dt:
                items.append({"text": h.get("text", ""),
                              "done": dt.isoformat() in (h.get("records") or [])})
        return items

    def close_day(self):
        if getattr(self, "day_win", None):
            try:
                self.day_win.destroy()
            except Exception:
                pass
            self.day_win = None

    def show_day(self, dt):
        """点日历某天 → 弹出当天打卡详情"""
        self.close_day()

        items = self.day_items(dt)
        total = len(items)
        done = sum(1 for i in items if i.get("done"))

        win = tk.Toplevel(self.root)
        win.overrideredirect(True)
        win.configure(bg=LINE)
        win.attributes("-topmost", True)
        self.day_win = win

        box = tk.Frame(win, bg=CARD)
        box.pack(padx=1, pady=1, fill="both", expand=True)

        head = tk.Frame(box, bg=CARD)
        head.pack(fill="x", padx=10, pady=(8, 4))
        title = "%d-%02d-%02d %s" % (dt.year, dt.month, dt.day, WEEK[dt.weekday()])
        tk.Label(head, text=title, bg=CARD, fg=FG,
                 font=(FONT, 9, "bold")).pack(side="left")
        x = tk.Label(head, text="\u2715", bg=CARD, fg=MUTED, cursor="hand2",
                     font=(FONT, 8))
        x.pack(side="right")
        x.bind("<Button-1>", lambda e: self.close_day())

        body = tk.Frame(box, bg=CARD)
        body.pack(fill="both", expand=True, padx=10, pady=(0, 6))

        if not items:
            text = "还没到这一天" if dt > today() else "这天还没有长期任务"
            tk.Label(body, text=text, bg=CARD, fg=MUTED, font=(FONT, 9)).pack(pady=14)
        else:
            for it in items[:12]:
                row = tk.Frame(body, bg=CARD)
                row.pack(fill="x", pady=1)
                ok = bool(it.get("done"))
                tk.Label(row, text=("\u2611" if ok else "\u2610"), bg=CARD,
                         fg=(DONE_GREEN if ok else MUTED),
                         font=(SYMBOL, 11)).pack(side="left", padx=(0, 5))
                tk.Label(row, text=it.get("text", ""), bg=CARD,
                         fg=(DONE_TEXT if ok else FG), font=(FONT, 9),
                         anchor="w", justify="left",
                         wraplength=220).pack(side="left", fill="x", expand=True)
            if len(items) > 12:
                tk.Label(body, text="… 还有 %d 条" % (len(items) - 12), bg=CARD,
                         fg=MUTED, font=(FONT, 8)).pack(anchor="w")

        foot = tk.Frame(box, bg=HEAD)
        foot.pack(fill="x")
        if total:
            color = DONE_GREEN if done == total else "#b03a3a"
            tk.Label(foot, text="已打卡 %d / %d" % (done, total), bg=HEAD,
                     fg=color, font=(FONT, 8, "bold")).pack(side="left", padx=10, pady=4)
        else:
            tk.Label(foot, text="—", bg=HEAD, fg=MUTED,
                     font=(FONT, 8)).pack(side="left", padx=10, pady=4)

        win.update_idletasks()
        w = win.winfo_reqwidth()
        h = win.winfo_reqheight()
        rx = self.root.winfo_rootx()
        ry = self.root.winfo_rooty()
        rw = self.root.winfo_width()
        rh = self.root.winfo_height()
        px = rx + max(0, (rw - w) // 2)
        py = ry + max(0, (rh - h) // 2 - 40)
        sw = self.root.winfo_screenwidth()
        sh = self.root.winfo_screenheight()
        w = max(240, w)
        px = max(4, min(px, sw - w - 4))
        py = max(4, min(py, sh - h - 40))
        win.geometry("%dx%d+%d+%d" % (w, h, px, py))

        win.bind("<Escape>", lambda e: self.close_day())
        self.root.after(120, lambda: self.root.bind("<Button-1>", self._close_day_if_outside, add="+"))

    def _close_day_if_outside(self, event=None):
        if not getattr(self, "day_win", None):
            return
        try:
            w = self.day_win
            px, py = w.winfo_rootx(), w.winfo_rooty()
            pw, ph = w.winfo_width(), w.winfo_height()
            mx = self.root.winfo_pointerx()
            my = self.root.winfo_pointery()
            if not (px <= mx <= px + pw and py <= my <= py + ph):
                self.close_day()
        except Exception:
            self.close_day()

    def build_calendar(self):
        self.close_day()
        for w in self.cal_frame.winfo_children():
            w.destroy()

        td = today()
        y, m = td.year, td.month

        head = tk.Frame(self.cal_frame, bg=BG)
        head.pack(fill="x")
        tk.Label(head, text="%d年%d月" % (y, m), bg=BG, fg=MUTED,
                 font=(FONT, 8, "bold")).pack(side="left")
        tk.Label(head, text="绿=全部打卡  红=漏了几天", bg=BG, fg=MUTED,
                 font=(FONT, 7)).pack(side="right")

        grid = tk.Frame(self.cal_frame, bg=BG)
        grid.pack(pady=(2, 0))

        for i, wd in enumerate(["一", "二", "三", "四", "五", "六", "日"]):
            tk.Label(grid, text=wd, bg=BG, fg=MUTED, font=(FONT, 7),
                     width=3).grid(row=0, column=i, padx=1)

        weeks = _cal.Calendar(firstweekday=0).monthdayscalendar(y, m)
        for r, week in enumerate(weeks, start=1):
            for c, d in enumerate(week):
                if d == 0:
                    tk.Label(grid, text="", bg=BG, width=3).grid(row=r, column=c, padx=1, pady=1)
                    continue
                dt = datetime.date(y, m, d)
                total, done = self.habit_day_stat(dt)
                if dt > td:
                    bg, fg = "#f7f1e2", "#cdc6b8"
                elif total == 0:
                    bg, fg = "#efe9db", MUTED
                elif done >= total:
                    bg, fg = "#a8d8b0", "#1f5f2c"
                else:
                    bg, fg = "#f0b6b6", "#8a2020"
                cell = tk.Label(grid, text=str(d), bg=bg, fg=fg,
                                font=(FONT, 7), width=3, pady=1, cursor="hand2")
                if dt == td:
                    cell.configure(relief="solid", bd=1)
                cell.grid(row=r, column=c, padx=1, pady=1)
                cell.bind("<Button-1>", lambda e, dt=dt: self.show_day(dt))
    # ================= 渲染 =================
    def render(self):
        for w in self.list_frame.winfo_children():
            w.destroy()
        self.update_tabs()
        # 「清除已完成」只对今日任务有意义
        try:
            if self.view == "habits":
                self.clear_btn.pack_forget()
            elif not self.clear_btn.winfo_ismapped():
                self.clear_btn.pack(side="left", padx=8, pady=8)
        except Exception:
            pass
        if self.view == "habits":
            self._render_habits()
            self.build_calendar()
        else:
            self._render_tasks()
            for w in self.cal_frame.winfo_children():
                w.destroy()

    def _render_habits(self):
        if not self.habits:
            tk.Label(
                self.list_frame, text="还没有长期任务\n在上面输入，按回车添加",
                bg=BG, fg=MUTED, font=(FONT, 9), justify="center",
            ).pack(pady=60)

        for i, h in enumerate(self.habits):
            done = self.habit_done_today(h)
            streak = self.habit_streak(h)
            row = tk.Frame(self.list_frame, bg=CARD, highlightthickness=1,
                           highlightbackground=LINE)
            row.pack(fill="x", pady=3)

            mark = tk.Label(
                row, text=("\u2611" if done else "\u2610"), bg=CARD,
                fg=(DONE_GREEN if done else MUTED),
                font=(SYMBOL, 14, "bold" if done else "normal"), cursor="hand2",
            )
            mark.pack(side="left", padx=(8, 6), pady=6)
            mark.bind("<Button-1>", lambda e, i=i: self.toggle_habit(i))

            f = tkfont.Font(family=FONT, size=10, overstrike=False)
            box = tk.Frame(row, bg=CARD)
            box.pack(side="left", fill="x", expand=True, pady=4)
            lbl = tk.Label(
                box, text=h["text"], bg=CARD, fg=FG, font=f,
                anchor="w", justify="left", wraplength=215,
            )
            lbl.pack(anchor="w")
            lbl.bind("<Button-1>", lambda e, i=i: self.toggle_habit(i))
            lbl.bind("<Button-3>", lambda e, i=i: self.edit_item("habit", i))

            # 第一行：创建时间（永远绝对）
            when = fmt_when(h)
            if when:
                l1 = tk.Label(box, text="%s 创建" % when, bg=CARD, fg=MUTED,
                              font=(FONT, 8), anchor="w")
                l1.pack(anchor="w")
                l1.bind("<Button-1>", lambda e, i=i: self.toggle_habit(i))

            # 第二行：累计打卡天数 + 连续天数
            total_days = len(set(h.get("records", [])))
            if total_days > 0:
                parts = ["累计打卡 %d 天" % total_days]
                if streak > 0:
                    parts.append("连续 %d 天" % streak)
                mtext = " · ".join(parts)
            else:
                mtext = "还没打过卡"
            mlbl = tk.Label(box, text=mtext, bg=CARD,
                            fg=(DONE_GREEN if done else MUTED), font=(FONT, 8),
                            anchor="w", justify="left", wraplength=215)
            mlbl.pack(anchor="w")
            mlbl.bind("<Button-1>", lambda e, i=i: self.toggle_habit(i))

            x = tk.Label(row, text="\u2715", bg=CARD, fg=MUTED, cursor="hand2",
                         font=(FONT, 9))
            x.pack(side="right", padx=(0, 8))
            x.bind("<Button-1>", lambda e, i=i: self.delete_habit(i))

        total = len(self.habits)
        done_n = sum(1 for h in self.habits if self.habit_done_today(h))
        self.count_lbl.config(text="今日已打卡 %d / %d" % (done_n, total))

    def _render_tasks(self):
        if not self.tasks:
            tk.Label(
                self.list_frame, text="还没有任务\n在上面输入，按回车添加",
                bg=BG, fg=MUTED, font=(FONT, 9), justify="center",
            ).pack(pady=60)

        for i, t in enumerate(self.tasks):
            done = bool(t.get("done"))
            row = tk.Frame(self.list_frame, bg=CARD, highlightthickness=1,
                           highlightbackground=LINE)
            row.pack(fill="x", pady=3)

            mark = tk.Label(
                row, text=("\u2611" if done else "\u2610"), bg=CARD,
                fg=(DONE_GREEN if done else MUTED),
                font=(SYMBOL, 14, "bold" if done else "normal"), cursor="hand2",
            )
            mark.pack(side="left", padx=(8, 6), pady=6)
            mark.bind("<Button-1>", lambda e, i=i: self.toggle(i))

            box = tk.Frame(row, bg=CARD)
            box.pack(side="left", fill="x", expand=True, pady=4)
            f = tkfont.Font(family=FONT, size=10, overstrike=done)
            lbl = tk.Label(
                box, text=t["text"], bg=CARD,
                fg=(DONE_TEXT if done else FG), font=f,
                anchor="w", justify="left", wraplength=300,
            )
            lbl.pack(anchor="w")
            lbl.bind("<Button-1>", lambda e, i=i: self.toggle(i))
            lbl.bind("<Button-3>", lambda e, i=i: self.edit_item("task", i))

            dtext = fmt_when(t)
            if dtext:
                extra = " · 已完成" if done else ""
                m = tk.Label(box, text="%s 创建%s" % (dtext, extra), bg=CARD,
                             fg=MUTED, font=(FONT, 8), anchor="w")
                m.pack(anchor="w")
                m.bind("<Button-1>", lambda e, i=i: self.toggle(i))

            x = tk.Label(row, text="\u2715", bg=CARD, fg=MUTED, cursor="hand2",
                         font=(FONT, 9))
            x.pack(side="right", padx=(0, 8))
            x.bind("<Button-1>", lambda e, i=i: self.delete(i))

        left = sum(1 for t in self.tasks if not t.get("done"))
        self.count_lbl.config(text="未完成 %d / 共 %d" % (left, len(self.tasks)))


def single_instance():
    try:
        ctypes.windll.kernel32.CreateMutexW(None, False, MUTEX_NAME)
        if ctypes.windll.kernel32.GetLastError() == 183:
            try:
                with open(SHOW_FLAG, "w", encoding="utf-8") as f:
                    f.write("1")
            except Exception:
                pass
            return False
    except Exception:
        pass
    return True


if __name__ == "__main__":
    if not single_instance():
        sys.exit(0)
    root = tk.Tk()
    TodoApp(root)
    root.mainloop()

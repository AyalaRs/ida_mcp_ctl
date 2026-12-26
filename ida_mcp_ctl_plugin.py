# -*- coding: utf-8 -*-
"""
ida_mcp_ctl — ida-mcp 控制插件 (启动 / 停止 / 重启)

菜单 Edit -> Plugins:
    ida-mcp: 启动…   → 打开控制面板 (模式 / IP / 端口 / 日志窗口 / 调试窗口 + 状态栏)
    ida-mcp: 停止    → 停止进程内 Nexus 服务 (ida_nexus.plugin.term) + 独立 uv 进程树
    ida-mcp: 重启    → 按已保存配置重启

控制面板 (模态对话框) 上直接提供 启动 / 停止 / 重启 / 关闭 四个按钮,
操作时按面板当前的控件取值并写回配置文件。

     配置保存至: <user_idadir>/plugins/data/ida_mcp_ctl/config.json
     PID  记录于: <user_idadir>/plugins/data/ida_mcp_ctl/server.pid
"""

import os
import sys
import json
import shutil
import subprocess

import idaapi
import ida_kernwin

try:
    import ida_diskio
except ImportError:
    ida_diskio = None

# ---------------------------------------------------------------------------
# 可选依赖: 进程内 IDA Nexus (官方 ida-mcp 插件)
# ---------------------------------------------------------------------------

try:
    import ida_nexus.plugin as _nexus_plugin
except ImportError:
    _nexus_plugin = None

# ---------------------------------------------------------------------------
# 常量 / 默认值
# ---------------------------------------------------------------------------
# 调试窗口: 使用 uv 全局 -v/--verbose (位于 run 之前); 官方 CLI 无 --debug 开关

DEFAULTS = {
    "target": "nexus",        # "nexus" | "http" | "dashboard"
    "mode": "http",            # 兼容旧键: "http" | "dashboard"
    "host": "127.0.0.1",
    "port": 60299,
    "dashboard_host": "127.0.0.1",
    "dashboard_port": 60300,
    "log_window": True,        # 选项2: 启动日志窗口
    "debug_window": False,     # 选项3: 启动调试窗口
}

_current_proc = None

# ---------------------------------------------------------------------------
# 路径解析
# ---------------------------------------------------------------------------

def _find_uv():
    """定位 uv.exe: 优先沿解释器目录向上找 Scripts/uv.exe, 再查 CONDA_PREFIX/PATH."""
    cands = []
    d = os.path.dirname(os.path.abspath(sys.executable))
    for _ in range(6):
        cands.append(os.path.join(d, "Scripts", "uv.exe"))
        nd = os.path.dirname(d)
        if nd == d:
            break
        d = nd
    if os.environ.get("CONDA_PREFIX"):
        cands.append(os.path.join(os.environ["CONDA_PREFIX"], "Scripts", "uv.exe"))
    if os.environ.get("UV"):
        cands.append(os.environ["UV"])
    w = shutil.which("uv")
    if w:
        cands.append(w)
    for c in cands:
        if c and os.path.isfile(c):
            return c
    return "uv"


def _find_project():
    """定位 plugins/ida-mcp 项目目录 (无论本文件是裸 .py 还是独立子目录)."""
    here = os.path.dirname(os.path.abspath(__file__))
    for _ in range(6):
        cand = os.path.join(here, "ida-mcp")
        if os.path.isdir(cand):
            return cand
        nd = os.path.dirname(here)
        if nd == here:
            break
        here = nd
    return None


def _data_dir():
    try:
        root = str(ida_diskio.get_user_idadir()) if ida_diskio else ""
    except Exception:
        root = ""
    if not root:
        root = os.path.join(os.environ.get("APPDATA", ""), "Hex-Rays", "IDA Pro")
    return os.path.join(root, "plugins", "data", "ida_mcp_ctl")


def _cfg_path():
    return os.path.join(_data_dir(), "config.json")


def _pid_path():
    return os.path.join(_data_dir(), "server.pid")


UV = _find_uv()
PROJECT_DIR = _find_project()

# ---------------------------------------------------------------------------
# 配置读写
# ---------------------------------------------------------------------------

def _load_cfg():
    cfg = dict(DEFAULTS)
    try:
        with open(_cfg_path(), "r", encoding="utf-8") as f:
            loaded = json.load(f)
        if isinstance(loaded, dict):
            for k in DEFAULTS:
                if k in loaded:
                    cfg[k] = loaded[k]
    except (OSError, ValueError):
        pass
    return cfg


def _save_cfg(cfg):
    try:
        os.makedirs(_data_dir(), exist_ok=True)
        with open(_cfg_path(), "w", encoding="utf-8") as f:
            json.dump(cfg, f, indent=2, ensure_ascii=False)
        return True
    except OSError as e:
        ida_kernwin.warning("保存配置失败: %s" % e)
        return False

# ---------------------------------------------------------------------------
# 进程控制
# ---------------------------------------------------------------------------

def _read_pid():
    try:
        with open(_pid_path(), "r", encoding="ascii") as f:
            return int((f.read().strip() or "0"))
    except (OSError, ValueError):
        return 0


def _write_pid(pid):
    try:
        os.makedirs(_data_dir(), exist_ok=True)
        with open(_pid_path(), "w", encoding="ascii") as f:
            f.write(str(pid))
    except OSError:
        pass


def _clear_pid():
    try:
        os.remove(_pid_path())
    except OSError:
        pass


def _clean_env():
    env = dict(os.environ)
    env.pop("PYTHONHOME", None)
    env.pop("PYTHONPATH", None)
    env["UV_PROJECT_ENVIRONMENT"] = os.path.join(_data_dir(), "venv")
    return env


def _build_cmd(cfg):
    mode = (cfg.get("mode") or "http").lower()
    if mode == "dashboard":
        sub = "dashboard"
        host = cfg.get("dashboard_host", DEFAULTS["dashboard_host"])
        port = cfg.get("dashboard_port", DEFAULTS["dashboard_port"])
    else:
        sub = "http"
        host = cfg.get("host", DEFAULTS["host"])
        port = cfg.get("port", DEFAULTS["port"])

    cmd = [UV]
    if cfg.get("debug_window"):
        cmd.append("-v")
    cmd += ["run", "--no-dev", "--project", PROJECT_DIR,
           "ida-mcp", sub, "--host", str(host), "--port", str(int(port))]
    return cmd


def _launch(cfg):
    global _current_proc

    if not PROJECT_DIR or not os.path.isdir(PROJECT_DIR):
        ida_kernwin.warning("未找到 ida-mcp 项目目录:\n%s" % (PROJECT_DIR or "<null>"))
        return None
    if not os.path.isfile(UV):
        ida_kernwin.warning("未找到 uv.exe:\n%s" % UV)
        return None

    cmd = _build_cmd(cfg)
    console = bool(cfg.get("log_window") or cfg.get("debug_window"))
    creationflags = (subprocess.CREATE_NEW_CONSOLE if console
                     else getattr(subprocess, "CREATE_NO_WINDOW", 0))

    try:
        proc = subprocess.Popen(cmd, cwd=PROJECT_DIR, env=_clean_env(),
                                creationflags=creationflags)
    except OSError as e:
        ida_kernwin.warning("启动 ida-mcp 失败: %s" % e)
        return None

    _current_proc = proc
    _write_pid(proc.pid)   # uv 父进程 PID; stop 时 taskkill /T /F 连同子进程一起结束
    return proc


# ---------------------------------------------------------------------------
# 进程内 Nexus 控制 (IDA 自身托管的 ida-mcp, 即官方 ida-mcp 插件)
# ---------------------------------------------------------------------------

def _nexus_server():
    """返回进程内 Nexus 的 NexusHTTPServer; 未运行时返回 None。"""
    if _nexus_plugin is None:
        return None
    comp = getattr(_nexus_plugin, "_component", None)
    session = getattr(comp, "session", None) if comp is not None else None
    return getattr(session, "server", None) if session is not None else None


def _nexus_url():
    srv = _nexus_server()
    return (getattr(srv, "url", "") or "") if srv is not None else ""


def _nexus_start():
    """启动进程内 Nexus (与官方 ida-mcp 插件同一入口: init + start)。"""
    if _nexus_plugin is None:
        ida_kernwin.warning("ida_nexus 不可用, 无法启动进程内 Nexus")
        return False
    url = _nexus_url()
    if url:
        ida_kernwin.msg("[ida_mcp_ctl] 进程内 Nexus 已在运行: %s\n" % url)
        return True
    if not _nexus_plugin.init(owner="ida-mcp"):
        ida_kernwin.warning("进程内 Nexus 初始化失败 (需要交互式 IDA GUI / Python 3.11+ / IDA 9.4+)")
        return False
    _nexus_plugin.start()
    url = _nexus_url()
    if url:
        ida_kernwin.msg("[ida_mcp_ctl] 已启动进程内 Nexus: %s\n" % url)
        return True
    ida_kernwin.msg("[ida_mcp_ctl] 进程内 Nexus 未启动 (该数据库可能已被其它提供者注册)\n")
    return False


def _nexus_stop():
    """停止进程内 Nexus (ida_nexus.plugin.term)。返回是否确实停止了服务。"""
    if _nexus_plugin is None:
        return False
    if getattr(_nexus_plugin, "_component", None) is None:
        return False
    url = _nexus_url()
    _nexus_plugin.term()
    if url:
        ida_kernwin.msg("[ida_mcp_ctl] 已停止进程内 Nexus: %s\n" % url)
        return True
    return False


# ---------------------------------------------------------------------------
# 独立服务进程控制 (uv run ida-mcp ...)
# ---------------------------------------------------------------------------

def _is_uv_process(pid):
    """该 PID 当前是否仍是一个 uv.exe 进程 (防止 PID 被复用后误杀/误报)。"""
    try:
        r = subprocess.run(["tasklist", "/FI", "PID eq %d" % pid, "/NH"],
                           capture_output=True, text=True)
    except OSError:
        return False
    return "uv.exe" in (r.stdout or "").lower()


def _standalone_pid():
    """当前独立 uv 进程树的 PID; 未运行时返回 0 (会校验 server.pid 是否仍对应 uv.exe)。"""
    if _current_proc is not None and _current_proc.poll() is None:
        return _current_proc.pid
    pid = _read_pid()
    if pid and _is_uv_process(pid):
        return pid
    if pid:
        _clear_pid()   # 过期 PID 记录
    return 0


def _kill_standalone(pid):
    """结束独立 uv 进程树; 先校验该 PID 仍是我们的 uv.exe, 避免 PID 复用误杀。"""
    try:
        probe = subprocess.run(["tasklist", "/FI", "PID eq %d" % pid, "/NH"],
                               capture_output=True, text=True)
    except OSError as e:
        ida_kernwin.warning("tasklist 执行失败: %s" % e)
        return False
    if "uv.exe" not in (probe.stdout or "").lower():
        ida_kernwin.msg("[ida_mcp_ctl] pid=%d 已不是独立 uv.exe, 跳过结束并清理过期 PID 记录\n" % pid)
        _clear_pid()
        return False
    try:
        r = subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"],
                           capture_output=True, text=True)
    except OSError as e:
        ida_kernwin.warning("taskkill 执行失败: %s" % e)
        return False
    _clear_pid()
    if r.returncode != 0:
        ida_kernwin.msg("[ida_mcp_ctl] taskkill 返回 %d: %s\n"
                        % (r.returncode, (r.stdout or r.stderr or "").strip()))
        return False
    ida_kernwin.msg("[ida_mcp_ctl] 已停止独立服务 pid=%d\n" % pid)
    return True


def _stop():
    """停止所有运行中的 ida-mcp: 进程内 Nexus + 独立 uv 进程树。"""
    global _current_proc
    stopped = False
    if _nexus_stop():
        stopped = True
    pid = _standalone_pid()
    if pid:
        _current_proc = None
        if _kill_standalone(pid):
            stopped = True
    if not stopped:
        ida_kernwin.msg("[ida_mcp_ctl] 未发现运行中的 ida-mcp 服务\n")
    return stopped
# ---------------------------------------------------------------------------
# 启动对话框 (交互选项)
# ---------------------------------------------------------------------------

def _status_text():
    url = _nexus_url()
    pid = _standalone_pid()
    return ("当前状态 — 进程内 Nexus: %s；独立服务: %s"
            % (url or "未运行", ("pid=%d" % pid) if pid else "未运行"))


def _start_dialog(cfg):
    """ida-mcp-ctl 控制面板 (模态)。面板上直接提供 启动 / 停止 / 重启 / 关闭 四个按钮。"""
    F = idaapi.Form

    target = (cfg.get("target") or "nexus").lower()
    if target not in ("nexus", "http", "dashboard"):
        target = "http" if cfg.get("mode") == "dashboard" else "http"
    tIdx = {"dashboard":2,"http":1,"nexus":0}.get(target, 0)

    # 选项1: 手动 IP / 端口；选项2: 日志窗口；选项3: 调试窗口
    cTarget   = F.RadGroupControl(("Nexus", "HTTP", "Dashboard"), tIdx)
    iHost     = F.StringInput(value=str(cfg.get("host", DEFAULTS["host"])))
    iPort     = F.NumericInput(F.FT_DEC, int(cfg.get("port", DEFAULTS["port"])))
    iDashHost = F.StringInput(value=str(cfg.get("dashboard_host", DEFAULTS["dashboard_host"])))
    iDashPort = F.NumericInput(F.FT_DEC, int(cfg.get("dashboard_port", DEFAULTS["dashboard_port"])))
    cLog      = F.ChkGroupControl(("启动日志窗口",), 1 if cfg.get("log_window") else 0)
    cDebug    = F.ChkGroupControl(("启动调试窗口",), 1 if cfg.get("debug_window") else 0)
    iStatus   = F.StringInput(value=_status_text())   # 只读状态栏 (表单初始化时禁用)

    # FormChangeCb 必须是表单的第一个控件; fid == -1 表示表单初始化
    def _on_form_change(fid):
        if fid == -1:
            try:
                form.EnableField(iStatus, False)
            except Exception:
                pass
        return 1

    def _collect():
        """按面板当前值组装配置。模态执行期间控件对象的 .value 不会刷新, 必须向表单查询。"""
        tgt = ("nexus", "http", "dashboard")[int(form.GetControlValue(cTarget))]
        return {
            "target":         tgt,
            "mode":           "dashboard" if tgt == "dashboard" else "http",
            "port":           int(form.GetControlValue(iPort)),
            "host":           str(form.GetControlValue(iHost)),
            "dashboard_host": str(form.GetControlValue(iDashHost)),
            "dashboard_port": int(form.GetControlValue(iDashPort)),
            "log_window":     bool(int(form.GetControlValue(cLog)) & 1),
            "debug_window":   bool(int(form.GetControlValue(cDebug)) & 1),
        }

    def _refresh_status():
        try:
            form.SetControlValue(iStatus, _status_text())
            form.RefreshField(iStatus)
        except Exception:
            pass

    def _on_button(code):
        try:
            if code == 1:                  # 启动
                _start_cfg(_collect())
            elif code == 2:                # 停止
                _stop()
            elif code == 3:                # 重启: 先停, 再按面板当前配置启动
                new_cfg = _collect()
                _stop()
                _start_cfg(new_cfg)
            elif code == 4:                # 关闭
                form.Close(0)
                return 1
        except Exception as e:
            ida_kernwin.warning("ida_mcp_ctl 操作失败: %r" % e)
        _refresh_status()
        return 1

    cChg     = F.FormChangeCb(_on_form_change)
    iStart   = F.ButtonInput(_on_button, code=1)
    iStop    = F.ButtonInput(_on_button, code=2)
    iRestart = F.ButtonInput(_on_button, code=3)
    iClose   = F.ButtonInput(_on_button, code=4)

    form = F(
        "STARTITEM {id:iHost}\n"
        "BUTTON YES NONE\n"
        "BUTTON CANCEL NONE\n"
        "ida-mcp-ctl\n\n"
        "{cChg}\n"
        "<#当前状态#状态:{iStatus}>\n"
        "<##启动目标##进程内 Nexus:{Nexus}> | <独立 HTTP 服务:{HTTP}> | <独立 Dashboard 服务:{Dashboard}>{cTarget}>\n"
        "<#监听地址#IP 地址:{iHost}>\n"
        "<#监听端口#端口:{iPort}>\n"
        "<#Dashboard 监听地址#Dashboard 主机:{iDashHost}>\n"
        "<#Dashboard 监听端口#Dashboard 端口:{iDashPort}>\n"
        "<启动日志窗口:{启动日志窗口}>{cLog}>\n"
        "<启动调试窗口:{启动调试窗口}>{cDebug}>\n"
        "\n"
        "<启动:{iStart}> <停止:{iStop}> <重启:{iRestart}> <关闭:{iClose}>\n",
        {
            "cChg": cChg, "iStatus": iStatus, "cTarget": cTarget,
            "iHost": iHost, "iPort": iPort,
            "iDashHost": iDashHost, "iDashPort": iDashPort,
            "cLog": cLog, "cDebug": cDebug,
            "iStart": iStart, "iStop": iStop, "iRestart": iRestart, "iClose": iClose,
        },
    )

    form.Compile()
    form.Execute()          # 启动/停止/重启在按钮回调里完成, 这里只负责显示与关闭
    form.Free()
    return None


# ---------------------------------------------------------------------------
# 动作
# ---------------------------------------------------------------------------

def _effective_target(cfg):
    tgt = (cfg.get("target") or "").lower()
    if tgt in ("nexus", "http", "dashboard"):
        return tgt
    # 旧配置只有 mode 键
    return "dashboard" if (cfg.get("mode") or "http").lower() == "dashboard" else "http"


def _start_one(cfg):
    if _effective_target(cfg) == "nexus":
        return _nexus_start()
    return _launch(cfg) is not None


def _start_cfg(new_cfg):
    """按给定配置启动 ida-mcp: 保存配置 -> 启动进程内 Nexus 或独立 uv 服务。"""
    saved = _save_cfg(new_cfg)           # 保存配置文件
    if _effective_target(new_cfg) == "nexus":
        _nexus_start()
    else:
        proc = _launch(new_cfg)
        if proc is not None:
            ida_kernwin.msg("[ida_mcp_ctl] 已启动 ida-mcp (mode=%s) pid=%d\n"
                            % (new_cfg["mode"], proc.pid))
    if not saved:
        ida_kernwin.msg("[ida_mcp_ctl] 警告: 配置未能保存\n")
    return new_cfg


def _do_start():
    _start_dialog(_load_cfg())


def _do_restart():
    cfg = _load_cfg()
    _stop()
    _start_one(cfg)


class _ActionHandler(idaapi.action_handler_t):
    def __init__(self, fn):
        idaapi.action_handler_t.__init__(self)
        self.fn = fn

    def activate(self, ctx):
        try:
            self.fn()
        except Exception as e:
            ida_kernwin.warning("ida_mcp_ctl 操作失败: %r" % e)
        return 1

    def update(self, ctx):
        return idaapi.AST_ENABLE_ALWAYS


class ida_mcp_ctl_plugin_t(idaapi.plugin_t):
    flags = 0
    comment = "ida-mcp-ctl"
    help = ""
    wanted_name = "ida_mcp_ctl"
    wanted_hotkey = ""

    def __init__(self):
        self._actions = []

    def _register(self, name, label, fn):
        desc = idaapi.action_desc_t(name, label, _ActionHandler(fn), None, None, -1)
        if idaapi.register_action(desc):
            self._actions.append(name)
            idaapi.attach_action_to_menu("Edit/Plugins/", name, idaapi.SETMENU_APP)

    def init(self):
        self._register("ida_mcp_ctl:start",   "ida-mcp: 启动…", _do_start)
        self._register("ida_mcp_ctl:stop",    "ida-mcp: 停止",   lambda: _stop())
        self._register("ida_mcp_ctl:restart", "ida-mcp: 重启",   _do_restart)
        return idaapi.PLUGIN_KEEP

    def run(self, arg):
        _do_start()

    def term(self):
        for name in self._actions:
            idaapi.detach_action_from_menu("Edit/Plugins/", name)
            idaapi.unregister_action(name)


def PLUGIN_ENTRY():
    return ida_mcp_ctl_plugin_t()
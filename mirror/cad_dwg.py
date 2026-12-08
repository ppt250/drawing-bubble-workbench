"""Save and reopen editable DWG using the local, licensed AutoCAD engine."""

import os
from pathlib import Path
import re
import shutil
import subprocess
from tempfile import TemporaryDirectory
from threading import Lock


_ENGINE = Lock()
_CHECK = re.compile(r"WB_DWG_OK\s+(\d+)\s+(\d+)\s+(\d+)\s+(\d+)")


class DwgError(RuntimeError):
    pass


def _paths():
    if os.name != "nt":
        raise DwgError("该服务器没有可用的 AutoCAD DWG 转换环境。")
    custom_exe = os.environ.get("WORKBUDDY_ACCORECONSOLE")
    roots = [Path(os.environ.get("ProgramFiles", r"C:\Program Files")) / "Autodesk"]
    roots.extend(Path(f"{drive}:/") for drive in "CD" if Path(f"{drive}:/").is_dir())
    programs = ([Path(custom_exe)] if custom_exe else []) + [
        path for root in roots for path in sorted(root.glob("AutoCAD*/accoreconsole.exe"), reverse=True)
    ]
    engine = next((path for path in programs if path.is_file()), None)
    if not engine:
        raise DwgError("没有找到 AutoCAD Core Console。请在装有 AutoCAD 的电脑上生成 DWG。")
    custom_template = os.environ.get("WORKBUDDY_ACAD_TEMPLATE")
    profiles = Path(os.environ.get("LOCALAPPDATA", str(Path.home() / "AppData/Local"))) / "Autodesk"
    options = ([Path(custom_template)] if custom_template else []) + sorted(
        profiles.glob("AutoCAD*/R*/*/Template/acadiso.dwt"), reverse=True
    )
    options += list(engine.parent.glob("Sample/Sheet Sets/Manufacturing/*.dwt"))
    template = next((path for path in options if path.is_file()), None)
    if not template:
        raise DwgError("没有找到 AutoCAD 公制模板 acadiso.dwt。")
    return engine, template


def _script_path(path):
    return '"' + path.as_posix() + '"'


def _run(engine, source, script, directory):
    try:
        process = subprocess.run(
            [str(engine), "/i", str(source), "/s", str(script), "/l", "en-US"],
            cwd=directory, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0), timeout=100, check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise DwgError("AutoCAD 未能完成 DWG 转换，请检查本机是否可以正常启动 AutoCAD。") from exc
    output = process.stdout
    transcript = output.decode("utf-16-le" if b"\x00" in output[:200] else "utf-8", errors="replace")
    return process.returncode, transcript


def save_dwg(source, target, count):
    """Publish a DWG only after AutoCAD reopens it and verifies its model."""
    engine, template = _paths()
    target = Path(target).resolve()
    with _ENGINE, TemporaryDirectory(prefix="cad-engine-", dir=target.parent) as temporary:
        folder = Path(temporary)
        dxf, dwg = folder / "source.dxf", folder / "model.dwg"
        shutil.copyfile(source, dxf)
        build = folder / "save.scr"
        build.write_text("\n".join((
            '(setq wb-dialog (getvar "FILEDIA"))', "_.FILEDIA", "0", "_.CMDECHO", "1",
            "_.DXFIN", _script_path(dxf), "_.TILEMODE", "1", "_.ZOOM", "_E",
            "_.SAVEAS", "2018", _script_path(dwg),
            '(setvar "FILEDIA" wb-dialog)', "_.QUIT", "",
        )), encoding="utf-8")
        _, _log = _run(engine, template, build, folder)
        if not dwg.is_file() or not dwg.read_bytes()[:6] == b"AC1032":
            raise DwgError("AutoCAD 没有保存有效的 DWG。请确认许可、用户配置和文件目录可用。")

        verify = folder / "verify.scr"
        verify.write_text("\n".join((
            '(setq wb-dims (ssget "_X" \'((0 . "DIMENSION")(410 . "Model"))))',
            '(princ (strcat "\\nWB_DWG_OK " (itoa (if wb-dims (sslength wb-dims) 0)) '
            '" " (itoa (cdr (assoc 62 (tblsearch "LAYER" "04_DIM")))) '
            '" " (itoa (cdr (assoc 62 (tblsearch "LAYER" "05_NOTE")))) '
            '" " (itoa (getvar "TILEMODE")) "\\n"))',
            "_.QUIT", "",
        )), encoding="ascii")
        code, transcript = _run(engine, dwg, verify, folder)
        checked = _CHECK.search(transcript)
        if code or not checked or tuple(map(int, checked.groups())) != (count, 2, 4, 1):
            raise DwgError("重开 DWG 时，原生尺寸数量、黄青图层或模型空间核验未通过。")
        os.replace(dwg, target)

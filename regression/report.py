"""Pure, self-contained HTML renderer for the ThinWalls regression run.

Only caller-supplied relative report paths and the three fixed local artefact
names can become links. Source names, diagnostics and command lines are text.
"""
from __future__ import annotations

from collections import Counter
from datetime import datetime
from html import escape
import json
import math
import re
from subprocess import list2cmdline


_STATUS = {
    "pass": "通过", "regression": "发现退化", "incompatible": "不可比较",
    "error": "运行失败", "superseded": "已有更新", "running": "运行中",
    "unknown": "未判定",
}
_TRIGGER = {"manual": "手动运行", "watch": "文件变更触发", "startup": "启动时运行"}
_PARTS = {"Step": "阶梯薄墙", "Wedge": "线性薄楔", "Tip": "锥尖", "Pair": "双薄片", "Control": "厚壁对照"}
_TOTALS = {"wall": "薄壁与锥尖", "gap": "间隙中心", "control": "厚壁对照"}
_ENV = {
    "slicer": "切片器", "slicer_version": "切片器版本", "python": "Python",
    "fixture_sha256": "输入工程 SHA-256", "manifest_sha256": "采样清单 SHA-256", "verify_sha256": "测量脚本 SHA-256",
}
# A run directory is a single leaf. Neither URL schemes nor path traversal
# other than reaching the sibling run directory belong in an offline report.
_LEAF = r"[a-zA-Z0-9_-][a-zA-Z0-9_.-]*"
_HISTORY = re.compile(rf"(?:(?:\.\./|\./)?{_LEAF}/)?report\.html")
_PREFIX = re.compile(rf"(?:\./)?{_LEAF}/")


def _text(value):
    return escape(str(value) if value is not None and value != "" else "—", quote=True)


def _dict(value):
    return value if isinstance(value, dict) else {}


def _list(value):
    return value if isinstance(value, (list, tuple)) else []


def _status(raw):
    return raw if isinstance(raw, str) and raw in _STATUS else "unknown"


def _badge(raw):
    state = _status(raw)
    return f'<span class="badge {state}">{_STATUS[state]}</span>'


def _num(value):
    return type(value) in (int, float) and math.isfinite(value)


def _fmt(value, *, signed=False):
    if value is None or value == "":
        return "—"
    if isinstance(value, bool):
        return "是" if value else "否"
    if not _num(value):
        return _text(value)
    if value == 0:
        return "0"
    sign = "+" if signed and value > 0 else ""
    if int(value) == value:
        return sign + format(int(value), ",")
    if abs(value) < 1e-6:
        return sign + format(value, ".3g")
    return sign + format(value, ",.6f").rstrip("0").rstrip(".")


def _value(metric, field, *, count=False):
    value = metric.get(field)
    if value is None:
        return "未命中" if metric.get("key") == "tip_height" and field != "delta" else "—"
    if metric.get("key") in ("geometry_unchanged", "xml_unchanged") and field != "delta":
        return "是" if value else "否"
    result = _fmt(value, signed=field == "delta")
    if count and _num(metric.get("count")) and _num(value):
        result += f'<small> / {_fmt(metric["count"])}</small>'
    return result


def _elapsed(value):
    if not _num(value) or value < 0:
        return "—"
    sec = round(value, 1)
    hours, sec = divmod(sec, 3600)
    minutes, sec = divmod(sec, 60)
    return ((f"{int(hours)} 时 " if hours else "") +
            (f"{int(minutes)} 分 " if minutes or hours else "") + f"{sec:.1f} 秒")


def _when(value):
    if not value:
        return "—"
    try:
        dt = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        return dt.isoformat(sep=" ", timespec="seconds").replace("+", " +")
    except ValueError:
        return _text(value)


def _code(value):
    if isinstance(value, (list, tuple, dict)):
        value = json.dumps(value, ensure_ascii=False, sort_keys=True, indent=2)
    return "<code>" + _text(value) + "</code>"


def _hash(value):
    if not value:
        return ""
    return f'<code title="{_text(value)}">{_text(str(value)[:12])}</code>'


def _artifacts(summary, valid):
    prefix = summary.get("artifact_prefix", "")
    if not valid or not isinstance(prefix, str) or (prefix and not _PREFIX.fullmatch(prefix)):
        return ""
    links = []
    for name, label in (("repaired.3mf", "修复工程"), ("measurements.json", "测量明细"), ("summary.json", "运行摘要")):
        links.append(f'<a download href="{_text(prefix + name)}">{label}</a>')
    return '<div class="downloads">' + "".join(links) + "</div>"


def _baselines(summary):
    return [
        ("上版", _dict(summary.get("previous")), _dict(summary.get("comparison"))),
        ("固定基准", _dict(summary.get("reference")), _dict(summary.get("baseline_comparison"))),
    ]


def _ref(label, run, comparison):
    name = run.get("id") or ("V1.3" if label == "固定基准" else "")
    title = "固定 V1.3 基准" if label == "固定基准" else label
    if label == "上版" and name == "V1.3":
        title += "（沿用固定基准）"
    details = " ".join([_text(name), _hash(run.get("code_hash"))]) if name or run.get('code_hash') else "暂无记录"
    state = _badge(comparison.get("status")) if comparison else '<span class="badge">暂无对照</span>'
    return (f'<div class="reference"><div><strong>{title}</strong> {state}</div>'
            f'<small>{details}</small></div>')


def _diagnostics(summary, bases):
    messages = []
    seen = set()
    for label, values in [("", summary.get("reasons"))] + [(a, c.get("reasons")) for a, _, c in bases]:
        for text in [values] if isinstance(values, str) else _list(values):
            if not text or str(text) in seen:
                continue
            seen.add(str(text))
            messages.append("<li>" + (f"<strong>{label}</strong>　" if label else "") + _text(text) + "</li>")
    status = _status(summary.get("status"))
    default = {
        "running": "测量尚未完成，本页暂不显示最终结果。",
        "error": "运行未完成，请查看任务日志。",
        "superseded": "运行期间检测到新版本，请查看较新的记录。",
        "incompatible": "输入或环境与对照条件不同，无法作出同条件判断。",
        "regression": "有检查项退化，详见下方标出的指标。",
    }
    if not messages and status in default:
        messages.append(f"<li>{default[status]}</li>")
    if not messages:
        return ""
    return f'<section class="notes {status}"><ul>' + "".join(messages) + "</ul></section>"


def _can_compare(comparison):
    return comparison.get("status") in ("pass", "regression")


def _wall_summary(bases):
    totals = [_dict(c.get("totals")) if _can_compare(c) else {} for _, _, c in bases]
    rows = []
    for key, label in _TOTALS.items():
        records = [_dict(t.get(key)) for t in totals]
        current = next((r for r in records if _num(r.get("current"))), None)
        if not current:
            continue
        n, count = current.get("current"), current.get("count")
        ratio = f"{100*n/count:.2f}%" if _num(count) and count > 0 else "—"
        bar = ""
        if _num(count) and count > 0 and 0 <= n <= count:
            bar = f'<meter min="0" max="{count}" value="{n}" aria-label="{label}覆盖率">{ratio}</meter>'
        row = [f'<tr class="{key}"><th scope="row">{label}</th><td>{_fmt(current.get("before"))}</td>',
               f'<td class="now"><strong>{_fmt(n)}</strong> / {_fmt(count)}</td><td>{bar}<span class="rate">{ratio}</span></td>']
        for r in records:
            old = r.get("previous")
            delta = r.get("delta")
            info = ""
            if _num(r.get("gained")) and _num(r.get("lost")):
                gain, loss = r["gained"], r["lost"]
                gain_label, loss_label = ("新增覆盖", "解除覆盖") if key == "gap" else ("恢复", "丢失")
                info = (f'<small>{gain_label} {_fmt(gain)}　{loss_label} {_fmt(loss)}</small>')
            row.append(f'<td>{_fmt(old)}<span class="delta">（{_fmt(delta, signed=True)}）</span>{info}</td>' if r else '<td>—</td>')
        rows.append("".join(row) + "</tr>")
    if not rows:
        return ""
    return (
        '<section><h2>走线覆盖</h2><p class="hint">按固定采样点统计。薄壁和对照件的覆盖率越高越好，间隙中心应保持空白。</p>'
        '<div class="scroll"><table class="overview"><thead><tr>'
        '<th>采样位置</th><th>原件</th><th>本次命中 / 总点数</th><th>本次覆盖率</th>'
        '<th>上版与净变化</th><th>V1.3 与净变化</th></tr></thead><tbody>'
        + "".join(rows) + '</tbody></table></div></section>')


def _index(comparison):
    if not _can_compare(comparison):
        return {}
    index = {}
    for row in _list(comparison.get("rows")):
        if not isinstance(row, dict):
            continue
        key = str(row.get("key",row.get("name","")))
        metrics = {str(m.get("key")):m for m in _list(row.get("metrics")) if isinstance(m,dict)}
        index[key] = row, metrics
    return index


def _metric_rows(bases):
    indexes = [_index(c) for _, _, c in bases]
    events = [Counter((str(d.get('id')),d.get('change')) for d in _list(c.get('details'))
                      if isinstance(d,dict)) for _,_,c in bases]
    groups = []
    keys = dict.fromkeys(k for index in indexes for k in index)
    for key in keys:
        pair = [index.get(key,({},{})) for index in indexes]
        available = [row for row, _ in pair if row]
        name = available[0].get("name") or key
        local = _PARTS.get(name, "")
        plate = available[0].get("plate")
        plate_text = (f'第 {_text(plate)} 盘 · ' if plate is not None else "") + f"编号 {_text(key)}"
        fields = list(dict.fromkeys(k for _, metrics in pair for k in metrics))
        if not fields:
            continue
        group = ['<tbody>']
        for i,field in enumerate(fields):
            records = [metrics.get(field,{}) for _, metrics in pair]
            actual = records[0] or records[1]
            regressed = any(m.get("status")=="regression" for m in records)
            group.append('<tr class="problem">' if regressed else '<tr>')
            if i==0:
                part = (_text(local) + " · " if local else "") + _text(name)
                group.append(f'<th class="piece" scope="rowgroup" rowspan="{len(fields)}">{part}<small>{plate_text}</small></th>')
            label = _text(actual.get("label") or field)
            unit = ' <small>'+_text(actual["unit"])+'</small>' if actual.get("unit") else ""
            group.append(f'<th scope="row">{label}{unit}</th>')
            group.append(f'<td class="now">{_value(actual,"current",count=True)}</td>')
            for j,m in enumerate(records):
                if not m:
                    group.append('<td>—</td><td>—</td>')
                    continue
                state = _status(m.get("status"))
                reason = f'<small>{_text(m["reason"])}</small>' if m.get("reason") else ""
                if field in ("wall_hits","control_hits"):
                    gained, lost = events[j][key,"恢复走线"], events[j][key,"新增缺失"]
                    if gained or lost:
                        reason = f'<small>恢复 {_fmt(gained)}　丢失 {_fmt(lost)}</small>'
                mark = _badge(state) if state in ("regression","incompatible","error") else ""
                group.append(f'<td>{_value(m,"baseline")}</td>')
                group.append(f'<td class="diff {state}">{_value(m,"delta")} {mark}{reason}</td>')
            group.append("</tr>")
        groups.append("".join(group)+"</tbody>")
    if not groups:
        return ""
    return (
        '<section><h2>逐件核对</h2><p class="hint">差值为本次减去对应基准。红色行标出退化项，即使总数持平也要检查丢失的测点。</p>'
        '<div class="scroll"><table class="metrics"><thead><tr><th>零件</th><th>指标</th><th>本次</th>'
        '<th>上版</th><th>较上版</th><th>V1.3</th><th>较 V1.3</th></tr></thead>'
        + "".join(groups) + '</table></div></section>')


def _changes(bases):
    blocks = []
    for label, _, comparison in bases:
        if not _can_compare(comparison) and comparison.get('status')!='incompatible':
            continue
        changes = [c for c in _list(comparison.get("details")) if isinstance(c,dict)]
        if not changes:
            continue
        changes.sort(key=lambda c:c.get("status")!="regression")
        count = sum(c.get("status")=="regression" for c in changes)
        body = []
        for item in changes:
            cls = ' class="problem"' if item.get("status")=="regression" else ""
            kind = _TOTALS.get(item.get("kind")) or item.get('kind')
            xyz = _list(item.get("xyz"))
            pos = "，".join(_fmt(v) for v in xyz) if xyz else "—"
            body.append(f'<tr{cls}><th scope="row">{_text(item.get("id"))}</th><td>{_text(kind)}</td>'
                        f'<td>{_text(item.get("change"))}</td><td>{pos}</td><td>{_fmt(item.get("width"))}</td>'
                        f'<td>{_fmt(item.get("previous"))}</td><td>{_fmt(item.get("current"))}</td></tr>')
        explanation = ('原片有变动，无法归因' if comparison.get('status')=='incompatible' else f'{count} 条判为退化')
        blocks.append(
            f'<details><summary>与{label}相比　{len(changes)} 条变化，{explanation}</summary>'
            '<div class="scroll coordinate"><table><thead><tr><th>编号</th><th>采样位置</th><th>变化</th>'
            '<th>X，Y，Z（mm）</th><th>宽度（mm）</th><th>对照</th><th>本次</th></tr></thead><tbody>'
            + "".join(body) + '</tbody></table></div></details>')
    if not blocks:
        return ""
    return '<section><h2>定位变化</h2>' + "".join(blocks) + '</section>'


def _history(runs):
    body = []
    for run in _list(runs):
        if not isinstance(run,dict):
            continue
        href = run.get("href")
        name = _text(run.get("id"))
        if isinstance(href,str) and _HISTORY.fullmatch(href):
            name = f'<a href="{_text(href)}">{name}</a>'
        body.append(f'<tr><th scope="row">{name}</th><td>{_when(run.get("started_at"))}</td>'
                    f'<td>{_badge(run.get("status"))}</td><td>{_fmt(run.get("wall_hits"))}</td>'
                    f'<td>{_elapsed(run.get("elapsed_seconds"))}</td><td>{_hash(run.get("code_hash"))}</td></tr>')
    if not body:
        return ""
    return ('<section><h2>最近运行</h2><div class="scroll"><table class="history">'
            '<thead><tr><th>运行记录</th><th>开始时间</th><th>状态</th><th>薄壁命中点数</th><th>耗时</th><th>代码摘要</th></tr></thead>'
            '<tbody>'+"".join(body)+'</tbody></table></div></section>')


def _fields(values,labels=None):
    names=labels or {}
    return '<dl>'+"".join(f'<div><dt>{_text(names.get(k,k))}</dt><dd>{_code(v)}</dd></div>'
                           for k,v in values.items())+'</dl>'


def _reproduction(summary,bases):
    changed = _list(summary.get('changed_files'))
    labels = ('上版','固定 V1.3 基准')
    code = {'本次代码 SHA-256':summary.get('code_hash')}
    for i,(_,run,_) in enumerate(bases):
        if run.get("code_hash"):
            code[labels[i]+' SHA-256']=run['code_hash']
    for key, name in [('snapshot_sha256','源码快照 SHA-256'),('measurements_sha256','测量结果 SHA-256'),
                      ('repaired_sha256','修复工程 SHA-256'),('repaired_ids','回填对象编号')]:
        if key in summary:
            code[name]=summary[key]
    env = _dict(summary.get("environment"))
    pieces = ['<section><h2>变动与复现</h2>']
    if changed:
        pieces.append('<div class="changes"><strong>变动文件 · '+str(len(changed))+'</strong><ul>')
        pieces.extend('<li>'+_code(v)+'</li>' for v in changed)
        pieces.append('</ul></div>')
    else:
        pieces.append('<p class="hint">本次没有列出变动文件。</p>')
    command=summary.get("command")
    if command:
        if isinstance(command,(list,tuple)):
            command=list2cmdline([str(item) for item in command])
        pieces.append('<h3>复现命令</h3><pre>'+_text(command)+'</pre>')
    pieces.append('<h3>运行环境</h3>'+_fields({**env,**code},_ENV))
    params=_dict(summary.get('parameters'))
    if params:
        pieces.append('<details><summary>修复参数</summary>'+_fields(params)+'</details>')
    sources=_dict(summary.get('source_files'))
    if sources:
        pieces.append(f'<details><summary>源码指纹 · {len(sources)} 个文件</summary>'+_fields(sources)+'</details>')
    return ''.join(pieces)+'</section>'


def _skirt(summary,key='skirt'):
    case=summary.get(key)
    if not case:
        if key=='skirt_original':
            return ''
        note=('本轮包含本机裙摆用例，尚无有效结果。' if summary.get('skirt_fixture')
              else '本机未配置裙摆用例，当前仅统计人工件。')
        return '<section><h2>裙摆 · 第一盘</h2><p>'+note+'</p></section>'
    previous,current=case['previous'],case['current']
    def row(name,old,new,goal):
        return (f'<tr><th>{name}</th><td>{old}</td><td>{new}</td>'
                f'<td>{new-old:+d}</td><td>{goal}</td></tr>')
    rows=[]
    for zone,label in [('A','下摆中央'),('B','左上转折')]:
        old,new=previous['zones'][zone],current['zones'][zone]
        def passed(data):
            return sum(x['crossings']>=2 and not x['split'] for x in data)
        rows.append(row(label+' · 双道贯通层',passed(old),passed(new),len(new)))
        rows.append(row(label+' · 断线层',sum(x['split'] for x in old),sum(x['split'] for x in new),0))
    rows.append(row('右端转角 · 投影透空层',len(previous['projected']['corner']),len(current['projected']['corner']),0))
    label='原件 · 位移上限 0.24 mm' if key=='skirt_original' else '修复 01 · 位移上限 0.18 mm'
    post=current.get('after')
    remaining=(f"单件扫描另有疑似断线 {_text(post['split_layers'])} 层、折返 {_text(post['return_layers'])} 层。"
               if post else '')
    return ('<section><h2>裙摆 · 第一盘　'+label+'　'+_badge(case['status'])+'</h2>'
            '<p>经典墙 · A1 mini · 0.08 mm 层高 · 底筏 '+_text(current['raft'])+' mm　对照 '+_text(case['previous_id'])+'</p>'
            '<div class="scroll"><table><thead><tr><th>局部实测</th><th>上次</th><th>本次</th><th>变化</th><th>目标</th></tr></thead>'
            '<tbody>'+''.join(rows)+'</tbody></table></div><p class="hint">回填后整盘实切。此项只判定三个指定区域，其他位置仍需复核。'+remaining+'</p></section>')


def render(summary:dict)->str:
    """Render a complete, offline UTF-8 report; no I/O or external resources."""
    status=_status(summary.get("status"))
    bases=_baselines(summary)
    context=_dict(summary.get('environment'))
    trigger=summary.get("trigger")
    task=_TRIGGER.get(trigger,trigger) if isinstance(trigger,str) else None
    elapsed = "尚未结束" if status=="running" else "耗时 "+_elapsed(summary.get("elapsed_seconds"))
    valid=status in ('pass','regression','incompatible') and any(
        _can_compare(c) and (c.get('rows') or c.get('totals')) for _,_,c in bases)
    header = (
        '<header><div class="product"><i aria-hidden="true"></i>破面拯救器 <span>Mesh Rescue</span></div>'
        f'<span class="slicer">Bambu Studio {_text(context.get("slicer_version"))}</span></header>'
        f'<main><div class="lead"><div><div class="title"><h1>薄壁回归报告</h1>{_badge(status)}</div>'
        f'<p>{_when(summary.get("started_at"))}　{_text(task)}　<span class="time">{elapsed}</span></p>'
        f'<p>运行 {_text(summary.get("id"))}　{_hash(summary.get("code_hash"))}</p></div>'
        f'{_artifacts(summary,valid and status!="incompatible")}</div><div class="baselines">'
        + "".join(_ref(*b) for b in bases) + '</div>')
    sections = [_diagnostics(summary,bases),_skirt(summary),_skirt(summary,'skirt_original')]
    if valid:
        sections.extend((_wall_summary(bases),_metric_rows(bases)))
    if valid or status=='incompatible':
        sections.append(_changes(bases))
    sections.extend((_history(summary.get("history")),_reproduction(summary,bases)))
    return ('<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">'
            '<meta name="viewport" content="width=device-width,initial-scale=1">'
            '<meta http-equiv="Content-Security-Policy" content="default-src \'none\'; style-src \'unsafe-inline\'; base-uri \'none\'; form-action \'none\'">'
            f'<title>薄壁回归报告 · {_STATUS[status]} · {_text(summary.get("id"))}</title>'
            f'<style>{_CSS}</style></head><body>'+header+''.join(sections)+
            '<footer>结果仅适用于本次测试件、工艺和切片版本。走线覆盖和几何缝宽不能代替实物验证。</footer>'
            '</main></body></html>')


_CSS = """
:root{--ink:#1c303c;--quiet:#4e6670;--rule:#d7e1e4;--teal:#006a62;--bad:#aa3027;--warn:#945613}
*{box-sizing:border-box}
body{margin:0;color:var(--ink);background:#edf2f4;font:14px/1.55 "Segoe UI Variable","Microsoft YaHei UI","PingFang SC",sans-serif;font-variant-numeric:tabular-nums;overflow-wrap:anywhere}
header,main{width:min(1140px,100% - 40px);margin-inline:auto}
header,.product,.title,.lead,.downloads,.baselines,.reference>div{display:flex;align-items:center;gap:12px;flex-wrap:wrap}
header,.lead{justify-content:space-between}
header{padding:19px 0}
.product{font-size:16px;font-weight:700;gap:9px}
.product span,.slicer,small,.hint,.lead p,footer{font-size:13px;color:var(--quiet);font-weight:400}
.product i{width:18px;height:18px;position:relative;display:inline-block;margin:0 6px 2px 4px;border:2px solid var(--teal);transform:scaleY(.62) rotate(45deg);background:white;box-shadow:4px 4px white,6px 6px var(--teal),10px 10px white,12px 12px var(--teal)}
main{background:white;border:1px solid var(--rule);border-radius:12px;overflow:hidden;margin-bottom:30px;box-shadow:0 3px 12px #153b4405}
.lead,section,footer{padding:24px 30px}
h1,h2,h3,p,ul,dl,dd{margin:0}
h1{font-size:25px;letter-spacing:.4px}
h2{font-size:18px;margin-bottom:12px}
h3{font-size:14px;margin:20px 0 8px}
.lead p{margin-top:3px}
.lead p:first-of-type{margin-top:8px}
.title{gap:14px}
.time{white-space:nowrap}
.badge{display:inline-flex;align-items:center;gap:5px;white-space:nowrap;font-weight:600;font-size:12px;line-height:1.5;padding:2px 9px;color:#536975;background:#edf1f4;border-radius:5px}
.badge::before{content:'';width:6px;height:6px;border-radius:50%;background:currentColor}
.title .badge{font-size:15px;padding:4px 11px}
.pass.badge{background:#ddf4eb;color:var(--teal)}
.badge.regression,.badge.error{color:var(--bad);background:#fce4e0}
.badge.incompatible{color:var(--warn);background:#fdf0d7}
.badge.running{color:#145e80;background:#e2f3fa}
a{color:var(--teal);text-underline-offset:3px}
a:focus-visible,summary:focus-visible{outline:2px solid #067cb6;outline-offset:3px}
.downloads{gap:8px}
.downloads a{border:1px solid #bdced2;border-radius:6px;text-decoration:none;padding:7px 12px;font-size:13px;white-space:nowrap}
.downloads a:first-child{color:white;border-color:var(--teal);background:var(--teal)}
.downloads a:hover{outline:2px solid var(--teal)}
.baselines{background:#f6faf9;border-top:1px solid var(--rule);gap:0}
.reference{padding:15px 30px;flex:1;min-width:220px}
.reference+.reference{border-left:1px solid var(--rule)}
.reference small{display:block;margin-top:5px}
.reference code{margin-left:8px}
.notes{padding-block:13px;background:#f2f6f8}
.notes.regression,.notes.error{background:#fff0ec;color:#8c2c22}
.notes.incompatible{background:#fff4df;color:#764314}
.notes ul{padding-left:19px;max-height:200px;overflow:auto}
li+li{margin-top:3px}
section,footer{border-top:1px solid var(--rule)}
.hint{margin:-5px 0 14px}
.scroll{overflow:auto;border:1px solid var(--rule);border-radius:7px}
table{border-spacing:0;border-collapse:separate;width:100%;min-width:680px;font-size:13px}
th,td{text-align:right;vertical-align:middle;padding:9px 12px;line-height:1.55}
th:first-child,tbody th{text-align:left}
thead th{background:#eef3f5;color:#415963;font-weight:600;position:sticky;top:0}
tbody th{font-weight:500}
tr+tr>*,thead+tbody>tr:first-child>*{border-top:1px solid #e5ecee}
tbody+tbody>tr:first-child>*{border-top:1px solid #b8cbcf}
tbody tr:hover{background:#f4f9fb}
td small,th.piece small{display:block;font-size:12px}
td.now{font-weight:650;background:#f1f9f7}
td.now small{display:inline}
.overview td{padding-block:13px}
.overview td strong{font-size:18px;color:#143d43}
.overview th:first-child{min-width:105px}
.overview td:nth-child(4){min-width:152px}
.delta{display:inline-block;color:var(--quiet);font-size:12px}
.rate{display:inline-block;width:60px}
meter{width:80px;vertical-align:middle;height:10px;appearance:none;border:0;border-radius:2px;overflow:hidden;background:#dae4e7;margin-right:6px}
meter::-webkit-meter-bar{height:10px;background:#dae4e7;border:0}
meter::-webkit-meter-optimum-value{background:var(--teal)}
.gap meter::-webkit-meter-optimum-value{background:#c54e1e}
meter::-moz-meter-bar{background:var(--teal)}
.metrics{table-layout:fixed;min-width:770px}
.metrics .piece{vertical-align:top;font-weight:650;background:#f8fafb}
.metrics thead th:nth-child(2){text-align:left;width:19%}
.metrics thead th:nth-child(3){width:13%}
.metrics thead th:nth-child(4),.metrics thead th:nth-child(6){width:10%}
.metrics th small{font-size:12px}
.problem,.problem td.now{background:#fff5f0}
.problem th,.diff.regression,.diff.regression small{color:var(--bad)}
.problem td.diff.regression{background:#ffe8df}
.problem .badge{font-size:11px}
.coordinate{max-height:560px}
details{padding:12px 0;border-top:1px solid var(--rule);margin-top:12px}
summary{cursor:pointer;color:var(--teal);font-weight:600}
details[open]>summary{margin-bottom:12px}
code,pre{font:12px/1.65 Consolas,"Microsoft YaHei UI",monospace;white-space:pre-wrap;overflow-wrap:anywhere}
dl>div{display:grid;grid-template-columns:minmax(170px,24%) 1fr;gap:12px;padding:7px 0;border-bottom:1px solid #eef2f3}
dt{font-size:13px;color:var(--quiet)}
.changes ul{columns:2;padding-left:18px;margin-top:5px}
.changes li{break-inside:avoid}
pre{background:#f2f6f7;border-left:3px solid var(--teal);padding:10px 14px}
footer{padding-block:14px;background:#f7fafb}
@media(max-width:790px){
 header,main{width:calc(100% - 18px)}
 .lead,section,footer,.reference{padding:17px 14px}
 .lead{gap:13px}
 h1{font-size:21px}
 h2{font-size:17px}
 .title .badge{font-size:13px}
 .downloads a{padding:6px 9px}
 .changes ul{columns:1}
 dl>div{display:block}
 dd{margin-top:2px}
 .reference{min-width:0}
 .reference code{display:block;margin:2px 0}
 .metrics .piece{position:sticky;left:0}
}
@media(max-width:500px){
 .reference{flex-basis:100%}
 .reference+.reference{border-left:0;border-top:1px solid var(--rule)}
 .reference code{display:inline}
 .slicer{font-size:12px}
}
@media screen and (max-width:720px){
 .overview,.overview tbody{display:block;min-width:0}
 .overview thead{position:absolute;width:1px;height:1px;overflow:hidden;clip-path:inset(100%)}
 .overview tr{display:grid;grid-template-columns:1fr 1fr;gap:6px;padding:11px}
 .overview tr+tr{border-top:1px solid var(--rule)}
 .overview tr>*{border:none;padding:0;min-width:0!important;text-align:left}
 .overview td:nth-child(4){grid-row:1;grid-column:2;text-align:right}
 .overview td:nth-child(2)::before{content:"原件　";color:var(--quiet)}
 .overview td.now{white-space:nowrap;text-align:right;color:var(--teal);background:none}
 .overview td.now::before{content:"本次　";color:var(--quiet);font-weight:400}
 .overview td.now strong{font-size:14px}
 .overview td:nth-child(5)::before,.overview td:nth-child(6)::before{color:var(--quiet);display:block;font-size:12px}
 .overview td:nth-child(5)::before{content:"上版与净变化"}
 .overview td:nth-child(6)::before{content:"V1.3 与净变化"}
 .overview meter{width:46px}
 .metrics .piece{width:107px}
 .metrics thead th:first-child{width:107px}
}
@media print{
 @page{size:A4 landscape;margin:10mm}
 body,main,header{background:white;width:100%;margin:0;border:0;box-shadow:none}
 body,table,small{font-size:10pt}
 .lead,section,.reference,footer{padding:10px}
 .downloads{display:none}
 .scroll,.notes ul,.coordinate{max-height:none;overflow:visible}
 tbody tr{break-inside:avoid}
 .overview,.metrics{min-width:0}
 th,td{padding:5px}
 h2,h3{break-after:avoid}
}
"""


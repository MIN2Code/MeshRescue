"""Compare ThinWalls measurements at the same design locations, never by row order.

This module has no slicer, package, GUI, or filesystem dependencies. The caller
is responsible for pinning the executable, source snapshot and external profiles.
"""
from collections import Counter, defaultdict
import math


GAP_TOLERANCE_MM = .001
KINDS = ('wall', 'gap', 'control')
LABELS = dict(wall='薄壁覆盖', gap='间隙中心覆盖', control='厚壁对照覆盖')
SETTINGS = {'nozzle_diameter', 'initial_layer_print_height', 'layer_height', 'line_width',
            'print_sequence', 'wall_generator', 'enable_support'}


def _check(ok, text):
    if not ok:
        raise ValueError(text)


def _number(x):
    _check(type(x) in (float, int) and math.isfinite(x), '测点数据含有无效数值')
    return x


def _vector(x):
    _check(isinstance(x, (tuple, list)) and len(x) == 3, '测点坐标或方向不完整')
    return tuple(_number(v) for v in x)


def _index(report):
    objs = report['objects']
    _check(isinstance(objs, dict) and objs and isinstance(report['measurements'], list), '缺少逐点测量数据')
    _check(report.get('repaired_sha256'), '缺少回填后工程的测量结果')
    probes = {}
    counts = Counter()
    for q in report['measurements']:
        oid, kind = q['id'], q['kind']
        _check(isinstance(oid, str) and oid in objs and kind in KINDS, '无法识别测点所属对象或类型')
        key = (oid, kind, _vector(q['xyz']))
        _check(key not in probes, f'对象 {oid} 有重复设计测点')
        _check(any(_vector(q['direction'])) and _number(q['width']) > 0, '设计测点方向或宽度无效')
        _check(_number(q['original_width_mm']) > 0, '原始网格截面宽度无效')
        for phase in ('before', 'after'):
            step = q[phase]
            _check(type(step['covered']) is bool, '缺少走线覆盖布尔值')
            if kind == 'gap':
                # A layer with no positive model extrusion has no three_hits field.
                _check('three_hits' in step or (step.get('layer') is None and not step['covered']),
                       '间隙探针缺少三点覆盖状态')
                _check(type(step.get('three_hits', False)) is bool, '间隙三点覆盖状态无效')
        _check(type(q['repaired_solid']) is bool, '缺少回填后的网格占用状态')
        if q['repaired_width_mm'] is not None:
            _check(_number(q['repaired_width_mm']) >= 0, '回填宽度为负')
        probes[key] = q
        counts[oid,kind] += 1
    expected = {}
    for oid, obj in objs.items():
        for k,r in obj['probes'].items():
            expected[oid,k] = r['count']
        if 'control' in obj['probes']:
            for k in ('xml_unchanged', 'geometry_unchanged'):
                _check(type(obj[k]) is bool, '缺少对照件完整性信息')
    _check(dict(counts) == expected and {kind for _,kind in counts} == set(KINDS),
           '测点数量或分类与对象清单不符')
    return probes


def _inputs(previous, current):
    for k, message in [('original_sha256', '原始 3MF 不一致'),
                       ('manifest_sha256', '设计清单不一致'), ('method', '测量方法不一致')]:
        _check(previous.get(k) and previous[k] == current.get(k), message)
    a, b = previous['objects'], current['objects']
    _check(a.keys() == b.keys(), '测试对象清单发生变化')
    for oid in a:
        for field in ('name', 'plate', 'faces'):
            _check(a[oid][field] == b[oid][field], f'对象 {oid} 的名称、盘号或原件面数发生变化')
    plates = {f"{obj['plate']}_{phase}" for obj in a.values() for phase in ('before','after')}
    _check(set(previous['gcode']) == set(current['gcode']) == plates, '切片盘号或测量阶段不一致')
    for plate in sorted(plates):
        x, y = previous['gcode'][plate], current['gcode'][plate]
        p, q = x['settings'], y['settings']
        _check(SETTINGS.issubset(p) and SETTINGS.issubset(q), '缺少完整切片参数')
        changed = sorted(k for k in set(p) | set(q) if k not in p or k not in q or p[k]!=q[k])
        _check(not changed, f"{plate} 切片参数发生变化（{'、'.join(changed)}）")
        if plate.endswith('_before'):
            _check(x['layers'] == y['layers'], f'{plate} 原片层数发生变化')
    p, q = _index(previous), _index(current)
    _check(p.keys() == q.keys(), '设计测点的对象、类型或坐标发生变化')
    groups = defaultdict(lambda:defaultdict(list))
    baseline_changes = []
    for key in sorted(p):
        x,y = p[key], q[key]
        _check(x['width'] == y['width'] and _vector(x['direction']) == _vector(y['direction'])
               and x['original_width_mm'] == y['original_width_mm'], '设计探针方向、厚度或原始几何发生变化')
        for field, label in [('covered','原片覆盖变化'), ('three_hits','原片间隙三点覆盖变化')]:
            old, new = x['before'].get(field, False), y['before'].get(field, False)
            if old != new:
                baseline_changes.append(_detail(y, label, old, new, 'incompatible'))
        groups[key[0]][key[1]].append((x,y))
    return groups, baseline_changes


def _detail(probe, change, previous, current, status):
    return dict(id=probe['id'],kind=probe['kind'],xyz=list(probe['xyz']),width=probe['width'],
                change=change,previous=previous,current=current,status=status)


def _counts(pairs):
    old = [x['after']['covered'] for x,_ in pairs]
    new = [y['after']['covered'] for _,y in pairs]
    return dict(count=len(pairs),before=sum(x['before']['covered'] for x,_ in pairs),
                previous=sum(old),current=sum(new),delta=sum(new)-sum(old),
                gained=sum(not a and b for a,b in zip(old,new)),
                lost=sum(a and not b for a,b in zip(old,new)))


def _row(oid, old, obj, groups, result):
    row = dict(key=oid,name=obj['name'],plate=obj['plate'],status='pass',metrics=[])

    def metric(key, label, unit, x, y, reason='', count=None):
        if reason:
            row['status'] = 'regression'
            result['reasons'].append(f"{obj['name']} · {reason}")
        delta = None if x is None or y is None else round(y-x, 9)
        row['metrics'].append(dict(key=key,label=label,unit=unit,baseline=x,current=y,delta=delta,
                count=count,status='regression' if reason else 'pass',reason=reason))

    def event(q, text, a, b, bad):
        result['details'].append(_detail(q,text,a,b,'regression' if bad else 'pass'))

    for kind, pairs in groups.items():
        c = _counts(pairs)
        size = c['count']
        gap = kind == 'gap'
        reason = ''
        if gap and c['gained']:
            reason = f"新增 {c['gained']} 个间隙中心被走线覆盖"
        elif not gap and c['lost']:
            reason = f"新增 {c['lost']} 个{'厚壁对照' if kind=='control' else '薄壁'}缺失点"
        elif kind == 'control' and c['current'] < size:
            reason = '厚壁对照存在缺失'
        metric(kind+'_hits', LABELS[kind], '点', c['previous'], c['current'], reason, size)
        if kind == 'wall':
            metric('wall_misses','薄壁缺失','点',size-c['previous'],size-c['current'],count=size)
        for x,y in pairs:
            a,b = x['after']['covered'], y['after']['covered']
            if a != b:
                text = (('新增间隙覆盖' if b else '间隙恢复') if gap else ('恢复走线' if b else '新增缺失'))
                event(y,text,a,b,b if gap else not b)

    if 'step_widths_mm' in obj:
        walls = groups['wall']
        for width in sorted({x['width'] for x,_ in walls}):
            c = _counts([(x,y) for x,y in walls if x['width']==width])
            reason = f"{width:.2f} mm 阶梯新增 {c['lost']} 个缺失点" if c['lost'] else ''
            metric(f'step_{width:.2f}',f'{width:.2f} mm 阶梯','点',c['previous'],c['current'],reason,c['count'])

    if 'after_highest_covered_probe_mm' in obj:
        old_z, new_z = [max((p[i]['xyz'][2] for p in groups['wall'] if p[i]['after']['covered']),
                            default=None) for i in (0,1)]
        lost_height = old_z is not None and (new_z is None or new_z < old_z)
        metric('tip_height','最高覆盖测点','mm',old_z,new_z,'锥尖最高覆盖点后退' if lost_height else '')

    if 'gap' in groups:
        probes = groups['gap']
        for key, label, test in [('gap_three_hits','间隙三点覆盖',lambda x:x['after'].get('three_hits',False)),
                                 ('gap_solid','实体封缝',lambda x:x['repaired_solid'])]:
            previous = current = added = 0
            for x,y in probes:
                a,b = test(x),test(y)
                previous += a
                current += b
                if a != b:
                    added += b
                    event(y,('新增' if b else '消除')+label,a,b,b)
            reason = f'新增 {added} 个{label}测点' if added else ''
            metric(key,label,'点',previous,current,reason,len(probes))

        def measured(q):
            return None if q['repaired_solid'] else q['repaired_width_mm']

        a,b = [min((measured(pair[i]) for pair in probes if measured(pair[i]) is not None),
                   default=None) for i in (0,1)]
        reason = ''
        if a is not None and b is None:
            reason = '无法测得剩余实体间隙'
        elif a is not None and a-b > GAP_TOLERANCE_MM + 1.e-9:
            # A pair with no printed walls has no printable separation to
            # defend. Show its mesh-width delta, but do not count the absence
            # of both walls as a superior gap. The fixed V1.3 guard still
            # applies, and any actual extrusion in the gap is always flagged.
            walls=groups.get('wall',[])
            empty_before=bool(walls) and not any(x['after']['covered'] for x,_ in walls)
            restored=any(y['after']['covered'] for _,y in walls)
            comparable=not (empty_before and restored)
            if comparable:
                reason = f'最小实体间隙缩小 {a-b:.4f} mm'
            x,y = next((x,y) for x,y in probes if measured(y)==b)
            event(y,'实体间隙变窄' if comparable else '前版双片均无走线，实体间隙缩小仅作提示',
                  measured(x),b,comparable)
        metric('gap_min_width','最小剩余间隙','mm',a,b,reason)

    if 'control' in groups:
        for key,label in [('geometry_unchanged','对照几何未改'),('xml_unchanged','对照 XML 未改')]:
            metric(key,label,'',int(old[key]),int(obj[key]),'' if obj[key] else label.replace('未改','发生变化'))
        missing = [(x,y) for x,y in groups['control'] if not y['repaired_solid']]
        if missing:
            for x,y in missing:
                event(y,'对照实体丢失',x['repaired_solid'],False,True)
            metric('control_solid','对照实体命中','点',sum(x['repaired_solid'] for x,_ in groups['control']),
                   len(groups['control'])-len(missing),f'对照件有 {len(missing)} 个实体测点消失',len(groups['control']))
    return row


def compare(previous, current):
    """Return JSON-safe counts and point transitions relative to a previous run.

    Summary numbers are recomputed from the measurements. A G-code hash may
    change when timestamps or machine comments change, so it is not a gate.
    """
    result = dict(status='pass',reasons=[],rows=[],totals={},details=[])
    try:
        groups, drift = _inputs(previous,current)
        if drift:
            result['details'] = drift
            raise ValueError(f'原片测点状态出现 {len(drift)} 处变化，不能归因于修复算法')
        for kind in KINDS:
            result['totals'][kind] = _counts([p for g in groups.values() for p in g.get(kind,[])])
        for oid in previous['objects']:
            result['rows'].append(_row(oid,previous['objects'][oid],current['objects'][oid],groups[oid],result))
        if result['reasons']:
            result['status'] = 'regression'
    except ValueError as exc:
        result.update(status='incompatible',reasons=[str(exc)],rows=[],totals={})
    except (KeyError, IndexError, AttributeError, TypeError, OverflowError):
        result.update(status='incompatible',reasons=['测量报告缺少必填字段或字段类型无效'],rows=[],totals={},details=[])
    return result

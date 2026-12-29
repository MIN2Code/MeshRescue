"""Render fixed probe results from verify.py. No mesh or G-code modifications."""
import argparse
from functools import lru_cache
import json
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont


INK, MUTED, LINE = "#102E38", "#526971", "#CDDBDE"
HIT, MISS, OPEN = "#077666", "#E86943", "#316BB0"
FONTDIR = Path("C:/Windows/Fonts")
S = 2


@lru_cache(None)
def font(size, bold):
    candidates = [FONTDIR/("msyhbd.ttc" if bold else "msyh.ttc"),
                  Path("/System/Library/Fonts/PingFang.ttc"),
                  Path("/usr/share/fonts/opentype/noto")/("NotoSansCJK-Bold.ttc" if bold else "NotoSansCJK-Regular.ttc")]
    for file in candidates:
        if file.exists():
            return ImageFont.truetype(str(file), size*S, index=2 if "NotoSans" in str(file) else 0)
    raise RuntimeError("需要安装微软雅黑、苹方或 Noto Sans CJK 中文字体。")


def plot(data):
    records = data["measurements"]
    if not data.get("repaired_sha256") or not all("after" in r for r in records):
        raise ValueError("请先通过 verify.py 同时核验原工程与修复工程。")
    names = {k:v["name"] for k,v in data["objects"].items()}
    def group(name, kind="wall"):
        return [r for r in records if names[r["id"]]==name and r["kind"]==kind]
    pair, gap = group("Pair"),group("Pair","gap")
    mid = gap[0]["xyz"][1]
    rows = [
        ("阶梯薄墙","第 1 盘   ·   8 档厚度",group("Step")),
        ("连续薄楔","第 1 盘   ·   0.72 → 0.08 mm",group("Wedge")),
        ("双片 · 负 Y 侧","第 2 盘   ·   厚 0.24 mm",[r for r in pair if r["xyz"][1]<mid]),
        ("双片 · 正 Y 侧","第 2 盘   ·   厚 0.24 mm",[r for r in pair if r["xyz"][1]>mid]),
        ("锥形尖端","第 2 盘   ·   32 边截锥",group("Tip")),
        ("双片间隙","第 2 盘   ·   原缝 0.32 mm",gap),
        ("厚壁对照","第 1 盘   ·   厚 1.20 mm",group("Control","control"))]
    if sum(len(points) for _,_,points in rows)!=len(records):
        raise ValueError("工程对象与基准件不匹配。")
    w,h = 1800,1276
    image = Image.new("RGB",(w*S,h*S),"#FAFCFC")
    draw = ImageDraw.Draw(image)
    def text(x,y,label,size=21,color=INK,bold=False,anchor="lm"):
        draw.text((x*S,y*S),label,font=font(size,bold),fill=color,anchor=anchor)
    def box(x,y,x2,y2,color):
        draw.rectangle((round(x*S),round(y*S),round(x2*S)-1,round(y2*S)-1),fill=color)
    totals = data["totals"]["wall"]
    n,old,new = (totals[k] for k in ("count","before_hits","after_hits"))
    wall = [r for r in records if r["kind"]=="wall"]
    if (len(wall),sum(r["before"]["covered"] for r in wall),sum(r["after"]["covered"] for r in wall)) != (n,old,new):
        raise ValueError("逐点记录与汇总数量不一致。")
    cfg=data["gcode"]["1_before"]["settings"]
    box(0,0,w,177,INK)
    text(58,40,"薄面拯救器    /    双盘基准件",23,"#98D7C9",True)
    text(58,95,"薄壁走线覆盖对比",46,"white",True)
    mode = "全局经典墙" if all(p["settings"]["wall_generator"]=="classic" for p in data["gcode"].values()) else ""
    text(58,147,f'喷嘴 {cfg["nozzle_diameter"]} mm     层高 {cfg["layer_height"]} mm     首层 {float(cfg["initial_layer_print_height"]):.2f} mm     无支撑     {mode}',21,"#DEEBEE")
    text(1742,41,f"薄壁与尖端  ·  {n:,} 个固定点，不含间隙和对照",22,"#D1E4E5",False,"rm")
    text(1742,93,f"{old/n:.1%}   →   {new/n:.1%}",50,"white",True,"rm")
    text(1742,148,f'恢复 {totals["gained"]:,} 点     新增缺失 {totals["lost"]:,} 点     仍未覆盖 {n-new:,} 点',22,"#98D7C9",True,"rm")
    text(58,218,"测试位置",25,INK,True)
    text(374,218,"原工程",25,INK,True)
    text(1082,218,"修复工程",25,INK,True)
    for left,color,label in [(1272,HIT,"有走线"),(1422,OPEN,"缝中无走线"),(1614,MISS,"不符预期")]:
        box(left,209,left+18,227,color)
        text(left+26,218,label,18)
    for index,(title,subtitle,points) in enumerate(rows):
        y=254+index*119
        tip = names[points[0]["id"]]=="Tip"
        is_gap = points[0]["kind"]=="gap"
        if is_gap:
            box(0,y,w,y+119,"#F0F6FC")
        box(58,y,1742,y+1,LINE)
        text(58,y+39,title,26,INK,True)
        text(58,y+80,subtitle,19,MUTED)
        xs=sorted({r["xyz"][2 if tip else 0] for r in points})
        zs=[0] if tip else sorted({r["xyz"][2] for r in points},reverse=True)
        if len(xs)*len(zs)!=len(points):
            raise ValueError("采样网格存在重复或缺失。")
        for left,phase in [(374,"before"),(1082,"after")]:
            good=0
            for r in points:
                x=xs.index(r["xyz"][2 if tip else 0])
                z=0 if tip else zs.index(r["xyz"][2])
                ok = bool(r[phase]["covered"]) != is_gap
                good += int(ok)
                dx,dy = 524/len(xs),58/len(zs)
                color=(OPEN if is_gap else HIT) if ok else MISS
                box(left+x*dx,y+18+z*dy,left+(x+1)*dx-.75,y+18+(z+1)*dy-1,color)
            text(left+134+524,y+37,f"{good} / {len(points)}",23,INK,True,"rm")
            text(left+134+524,y+73,"缝中无走线" if is_gap else "点被覆盖",17,MUTED,False,"rm")
            if index==0:
                for i,width in enumerate(sorted({r["width"] for r in points})):
                    text(left+(i+.5)*524/8,y+94,f"{width:.2f}",16,MUTED,False,"mm")
            elif is_gap:
                blocked=sum(bool(r[phase].get("three_hits")) for r in points)
                key="original_width_mm" if phase=="before" else "repaired_width_mm"
                values=[r[key] for r in points if r.get(key) is not None and
                        (phase=="before" or r.get("repaired_solid") is False)]
                width=f"最小实测几何间隙 {min(values):.3f} mm" if values else "未测得有效间隙"
                text(left,y+94,f"{width}    三点均被覆盖 {blocked} 处",17,MUTED)
            elif tip:
                z=max((r["xyz"][2] for r in points if r[phase]["covered"]),default=None)
                text(left,y+94,f"最高覆盖点 Z {z:.2f} mm" if z is not None else "没有覆盖点",17,MUTED)
            else:
                axis="Z" if tip else "X"
                text(left,y+94,f"{axis} {xs[0]:g} mm",16,MUTED)
                text(left+524,y+94,f"{xs[-1]:g} mm",16,MUTED,False,"rm")
    box(58,1087,1742,1088,LINE)
    text(58,1124,"每格对应一个设计点，按实际 G-code 线宽判定，不加额外容差。橙色表示实体缺线或间隙中出现走线。",22,INK,True)
    text(58,1178,"阶梯下方标注设计厚度（mm）。锥尖从左到右逐层升高。其余矩阵横向沿 X 展开，上排比下排高。",21,MUTED)
    text(58,1229,"空隙以中心点无走线计数，同时复查两个四分点。结果仅反映切片覆盖，实际成形及是否粘连需另行试打。",21,MUTED)
    return image.resize((w,h),Image.Resampling.LANCZOS)


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("input",type=Path)
    parser.add_argument("--output",type=Path)
    args=parser.parse_args()
    out=args.output or args.input.with_name("thin-walls.png")
    if out.suffix.lower()!=".png" or out.resolve()==args.input.resolve():
        parser.error("请指定独立 PNG 输出文件。")
    plot(json.loads(args.input.read_text(encoding="utf-8-sig"))).save(out)
    print(out)

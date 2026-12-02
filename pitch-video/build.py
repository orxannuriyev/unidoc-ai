"""Generates index.html + compositions/s1..s7.html (light theme). Run: python3 build.py"""
import json, pathlib
ROOT = pathlib.Path(__file__).parent
FONTS = (ROOT / "fonts.css").read_text()

BASE = """
    #root { position: absolute; inset: 0; font-family: "Archivo", sans-serif; color: #0B1B33; overflow: hidden; }
    .k { font-size: 28px; font-weight: 800; letter-spacing: .14em; color: #2563EB; }
    .h { font-size: 84px; font-weight: 800; letter-spacing: -.035em; line-height: 1.02; }
    .acc { color: #2563EB; } .cy { color: #0891B2; } .vi { color: #7C3AED; } .rd { color: #DC2626; } .gr { color: #059669; } .am { color: #D97706; }
    .card { background: #FFFFFF; border: 1.5px solid #E1E8F5; border-radius: 28px; box-shadow: 0 24px 60px rgba(28,58,120,.10), 0 2px 6px rgba(28,58,120,.05); }
    .grad { background: linear-gradient(90deg,#2563EB,#7C3AED); -webkit-background-clip: text; background-clip: text; color: transparent; }
    .ic { stroke: currentColor; fill: none; stroke-width: 2; stroke-linecap: round; stroke-linejoin: round; }
"""

def scene(sid, css, body, js):
    return f"""<template>
  <style>
{FONTS}
{BASE}
{css}
  </style>
  <div id="root" data-composition-id="{sid}" data-width="1920" data-height="1080">
{body}
  </div>
  <script>
    const tl = gsap.timeline({{ paused: true }});
    const blurIn = (s, at, d = 0.3) => tl.fromTo(s, {{ opacity: 0, filter: "blur(12px)" }}, {{ opacity: 1, filter: "blur(0px)", duration: d, ease: "power4.out" }}, at);
    const up = (s, at, st = 0, d = 0.6) => tl.fromTo(s, {{ opacity: 0, y: 40 }}, {{ opacity: 1, y: 0, duration: d, stagger: st, ease: "expo.out" }}, at);
    const pop = (s, at, st = 0) => tl.fromTo(s, {{ opacity: 0, scale: .7 }}, {{ opacity: 1, scale: 1, duration: .5, stagger: st, ease: "back.out(1.7)" }}, at);
    const out = (s, at) => tl.to(s, {{ opacity: 0, filter: "blur(12px)", y: -20, duration: .35, ease: "power3.in" }}, at);
{js}
    window.__timelines["{sid}"] = tl;
  </script>
</template>
"""

ICON = {
    "files": '<svg viewBox="0 0 24 24" class="ic"><path d="M14 3H6a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V9z"/><path d="M14 3v6h6M8 13h8M8 17h5"/></svg>',
    "clock": '<svg viewBox="0 0 24 24" class="ic"><circle cx="12" cy="12" r="9"/><path d="M12 7v5l3 2"/></svg>',
    "alert": '<svg viewBox="0 0 24 24" class="ic"><path d="M12 3 2 20h20z"/><path d="M12 10v4M12 17.5v.5"/></svg>',
    "check": '<svg viewBox="0 0 24 24" class="ic"><path d="m5 12 5 5 9-10"/></svg>',
    "x": '<svg viewBox="0 0 24 24" class="ic"><path d="M6 6l12 12M18 6 6 18"/></svg>',
}

# ---------------- S1 hook (12 s)
s1 = scene("s1", """
    #a-time { position: absolute; left: 0; right: 0; top: 150px; text-align: center; font-family: "IBM Plex Mono", monospace; font-size: 40px; color: #5B6B86; letter-spacing: .06em; }
    #a-title { position: absolute; left: 0; right: 0; top: 215px; text-align: center; font-size: 150px; font-weight: 800; letter-spacing: -.045em; }
    #a-title span { display: inline-block; }
    #a-count { position: absolute; left: 0; right: 0; top: 415px; display: flex; justify-content: center; }
    #a-pill { display: flex; align-items: baseline; gap: 18px; padding: 18px 44px; border-radius: 999px; background: #FEE2E2; border: 2px solid #FCA5A5; }
    #a-num { font-size: 96px; font-weight: 800; color: #DC2626; letter-spacing: -.03em; font-variant-numeric: tabular-nums; }
    #a-unit { font-size: 40px; font-weight: 700; color: #B91C1C; }
    #a-line { position: absolute; left: 0; right: 0; top: 620px; text-align: center; font-size: 58px; font-weight: 700; letter-spacing: -.02em; }
    .a-f { position: absolute; padding: 18px 26px; border-radius: 18px; background: #fff; border: 1.5px solid #E1E8F5; box-shadow: 0 16px 40px rgba(28,58,120,.12); font-family: "IBM Plex Mono", monospace; font-size: 28px; color: #334155; white-space: nowrap; display: flex; gap: 14px; align-items: center; }
    .a-f b { font-family: "Archivo"; font-size: 24px; color: #fff; padding: 4px 10px; border-radius: 8px; }
""", """
    <div id="a-time">06:40 · BAKI · XƏTT 1</div>
    <div id="a-title"><span>Xətt</span> <span>dayandı.</span></div>
    <div id="a-count"><div id="a-pill"><div id="a-num">0</div><div id="a-unit">dəqiqə</div></div></div>
    <div id="a-line">Səbəb datada idi — <span class="am">5 ayrı faylda.</span></div>
    <div class="a-f" id="a-f1" style="left:170px;top:770px"><b style="background:#2563EB">CSV</b>istehsal</div>
    <div class="a-f" id="a-f2" style="left:520px;top:860px"><b style="background:#059669">XLSX</b>dayanmalar</div>
    <div class="a-f" id="a-f3" style="left:850px;top:770px"><b style="background:#D97706">JSON</b>təmir</div>
    <div class="a-f" id="a-f4" style="left:1150px;top:860px"><b style="background:#7C3AED">PARQUET</b>sensorlar</div>
    <div class="a-f" id="a-f5" style="left:1480px;top:770px"><b style="background:#DC2626">PDF</b>hesabat</div>
""", """
    blurIn("#a-time", 0.2, .5);
    tl.fromTo("#a-title span", { opacity: 0, y: 60, filter: "blur(14px)" }, { opacity: 1, y: 0, filter: "blur(0px)", duration: .5, stagger: .18, ease: "expo.out" }, .6);
    pop("#a-pill", 1.6);
    const c = { v: 0 };
    tl.fromTo(c, { v: 0 }, { v: 455, duration: 3.2, ease: "power2.inOut", onUpdate: () => { document.querySelector("#a-num").textContent = Math.round(c.v); } }, 1.8);
    blurIn("#a-line", 5.6, .4);
    [[-300,-80,-8],[ -200,160,6],[0,-200,-4],[200,160,7],[300,-80,-6]].forEach(([x,y,r],i) =>
      tl.fromTo("#a-f"+(i+1), { opacity: 0, x: x, y: y, rotate: r*3 }, { opacity: 1, x: 0, y: 0, rotate: r, duration: .8, ease: "expo.out" }, 6.6 + i*.15));
""")

# ---------------- S2 problem (16 s)
s2 = scene("s2", """
    #b-head { position: absolute; left: 150px; top: 110px; }
    #b-cards { position: absolute; left: 150px; right: 150px; top: 300px; display: flex; gap: 36px; }
    .b-c { flex: 1; padding: 40px 40px 44px; }
    .b-i { width: 84px; height: 84px; border-radius: 24px; display: flex; align-items: center; justify-content: center; }
    .b-i svg { width: 44px; height: 44px; }
    .b-c h3 { font-size: 46px; font-weight: 800; margin-top: 26px; letter-spacing: -.02em; }
    .b-c p { font-size: 32px; color: #5B6B86; margin-top: 10px; line-height: 1.3; }
    #b-stats { position: absolute; left: 150px; right: 150px; top: 680px; display: flex; gap: 36px; }
    .b-s { flex: 1; display: flex; align-items: center; gap: 34px; padding: 34px 40px; }
    .b-n { font-size: 104px; font-weight: 800; letter-spacing: -.04em; line-height: 1; }
    .b-t { font-size: 32px; line-height: 1.3; font-weight: 600; }
    .b-t small { display: block; font-size: 28px; color: #8392AB; font-weight: 500; margin-top: 6px; }
""", f"""
    <div id="b-head"><div class="k">PROBLEM</div><div class="h" style="margin-top:14px">Data var. <span class="am">Cavab yoxdur.</span></div></div>
    <div id="b-cards">
      <div class="card b-c"><div class="b-i" style="background:#DBEAFE;color:#2563EB">{ICON['files']}</div><h3>Dağınıq data</h3><p>MES, ERP, təmir jurnalı, PDF hesabatlar — hər biri ayrı</p></div>
      <div class="card b-c"><div class="b-i" style="background:#FEF3C7;color:#D97706">{ICON['clock']}</div><h3>Əl ilə hesabat</h3><p>fayllar toplanır, birləşdirilir — saatlar, bəzən günlər</p></div>
      <div class="card b-c"><div class="b-i" style="background:#FEE2E2;color:#DC2626">{ICON['alert']}</div><h3>Gec qərar</h3><p>səbəb gec tapılır, nasazlıq təkrarlanır</p></div>
    </div>
    <div id="b-stats">
      <div class="card b-s" id="b-s1"><div class="b-n acc">$1,4T</div><div class="b-t">ən böyük 500 şirkətin illik plansız dayanma itkisi<small>Siemens, True Cost of Downtime 2024</small></div></div>
      <div class="card b-s" id="b-s2"><div class="b-n vi">68%</div><div class="b-t">müəssisə datası istifadəsiz qalır<small>Seagate / IDC, Rethink Data</small></div></div>
    </div>
""", """
    blurIn("#b-head", .2, .4);
    up(".b-c", 1.0, .45);
    tl.fromTo(".b-i", { scale: .4, rotate: -20 }, { scale: 1, rotate: 0, duration: .6, stagger: .45, ease: "back.out(2)" }, 1.1);
    up("#b-s1", 8.0); up("#b-s2", 10.6);
""")

# ---------------- S3 solution (8 s)
s3 = scene("s3", """
    #c-lock { position: absolute; left: 0; right: 0; top: 230px; display: flex; justify-content: center; align-items: center; gap: 40px; }
    #c-logo { width: 180px; height: 180px; filter: drop-shadow(0 24px 50px rgba(79,70,229,.35)); }
    #c-word { font-size: 160px; font-weight: 800; letter-spacing: -.045em; }
    #c-tag { position: absolute; left: 0; right: 0; top: 500px; text-align: center; font-size: 60px; font-weight: 700; letter-spacing: -.02em; }
    #c-flow { position: absolute; left: 0; right: 0; top: 700px; display: flex; justify-content: center; align-items: center; }
    .c-p { padding: 24px 52px; border-radius: 999px; font-size: 44px; font-weight: 800; background: #fff; border: 2px solid #BFD3FB; box-shadow: 0 14px 36px rgba(28,58,120,.10); }
    .c-l { width: 120px; height: 4px; background: linear-gradient(90deg,#93C5FD,#2563EB); transform-origin: left center; }
    #c-p3 { background: #ECFDF5; border-color: #6EE7B7; color: #047857; }
""", """
    <div id="c-lock"><img id="c-logo" src="assets/logo.svg" alt="" /><div id="c-word">UniDoc<span class="grad">AI</span></div></div>
    <div id="c-tag">Disconnected data. <span class="grad">Connected intelligence.</span></div>
    <div id="c-flow"><div class="c-p" id="c-p1">Sual</div><div class="c-l" id="c-l1"></div><div class="c-p" id="c-p2">Cavab</div><div class="c-l" id="c-l2"></div><div class="c-p" id="c-p3">Sübut</div></div>
""", """
    tl.fromTo("#c-logo", { opacity: 0, scale: .3, rotate: -30 }, { opacity: 1, scale: 1, rotate: 0, duration: .8, ease: "back.out(1.5)" }, .1);
    tl.fromTo("#c-word", { opacity: 0, clipPath: "inset(0 100% 0 0)" }, { opacity: 1, clipPath: "inset(0 0% 0 0)", duration: .7, ease: "power3.out" }, .5);
    blurIn("#c-tag", 1.5, .4);
    pop("#c-p1", 3.0); tl.fromTo("#c-l1", { scaleX: 0 }, { scaleX: 1, duration: .4, ease: "power2.inOut" }, 3.4);
    pop("#c-p2", 3.8); tl.fromTo("#c-l2", { scaleX: 0 }, { scaleX: 1, duration: .4, ease: "power2.inOut" }, 4.2);
    pop("#c-p3", 4.6);
""")

# ---------------- S4 product (70 s) — footage segments filled from SEG
SEG = json.loads((ROOT / "segments.json").read_text())
vids = "\n".join(
    f'        <video id="v{i}" class="clip" src="assets/rec/{s["src"]}" data-start="{s["at"]}" data-duration="{s["dur"]}" data-media-start="{s["from"]}"' + (f' data-playback-rate="{s["rate"]}"' if s.get("rate", 1) != 1 else "") + ' muted playsinline></video>'
    for i, s in enumerate(SEG["clips"]))
cos = "\n".join(f'      <div class="d-co" id="co{i}"><i></i><div>{c["t"]}{("<small>" + c["s"] + "</small>") if c.get("s") else ""}</div></div>' for i, c in enumerate(SEG["callouts"]))
steps = "".join(f'<div class="d-st" id="st{i}"><b></b><span>{n}</span></div>' for i, n in enumerate(SEG["steps"]))
js4 = ["tl.set('#d-cam',{scale:1,x:0,y:0},0);", "up('#d-top',0,0,.5);", "tl.fromTo('#d-frame',{opacity:0,scale:.94,y:30},{opacity:1,scale:1,y:0,duration:.8,ease:'expo.out'},0);"]
for i, c in enumerate(SEG["callouts"]):
    js4.append(f"tl.fromTo('#co{i}',{{opacity:0,x:-40}},{{opacity:1,x:0,duration:.5,ease:'expo.out'}},{c['a']});")
    js4.append(f"tl.to('#co{i}',{{opacity:0,x:-20,duration:.25,ease:'power3.in'}},{c['b'] - .25});")
for i, (at) in enumerate(SEG["step_at"]):
    for j in range(len(SEG["steps"])):
        js4.append(f"tl.to('#st{j} b',{{opacity:{1 if i == j else 0},duration:.3}},{at});")
        js4.append(f"tl.to('#st{j}',{{color:'{'#FFFFFF' if i == j else ('#2563EB' if j < i else '#8392AB')}',duration:.3}},{at});")
for (fx, fy, s, at, d) in SEG["cam"]:
    px, py = fx * 1600 / 1920, fy * 1600 / 1920
    js4.append(f"tl.to('#d-cam',{{scale:{s},x:{-s*(px-800)+0 if s!=1 else 0},y:{-s*(py-450) if s!=1 else 0},duration:{d},ease:'power2.inOut'}},{at});")
s4 = scene("s4", """
    #d-top { position: absolute; left: 160px; right: 160px; top: 38px; height: 76px; display: flex; align-items: center; justify-content: space-between; }
    #d-lab { display: flex; align-items: center; gap: 16px; font-size: 32px; font-weight: 800; }
    #d-lab img { width: 48px; height: 48px; }
    #d-steps { display: flex; gap: 8px; }
    .d-st { position: relative; padding: 12px 22px; border-radius: 999px; font-size: 28px; font-weight: 700; color: #8392AB; }
    .d-st b { position: absolute; inset: 0; border-radius: 999px; background: #2563EB; opacity: 0; box-shadow: 0 8px 20px rgba(37,99,235,.3); }
    .d-st span { position: relative; }
    #d-frame { position: absolute; left: 160px; top: 136px; width: 1600px; height: 900px; border-radius: 26px; overflow: hidden; background: #F4F7FD; box-shadow: 0 40px 100px rgba(28,58,120,.22), 0 0 0 1.5px #DCE5F5; }
    #d-cam { position: absolute; left: 0; top: 0; width: 1600px; height: 900px; transform-origin: 800px 450px; }
    #d-cam video { position: absolute; left: 0; top: 0; width: 1600px; height: 900px; object-fit: fill; }
    .d-co { position: absolute; left: 36px; bottom: 36px; display: flex; gap: 18px; align-items: stretch; padding: 22px 34px 22px 22px; border-radius: 20px; background: rgba(255,255,255,.97); box-shadow: 0 24px 60px rgba(15,29,49,.22); font-size: 40px; font-weight: 800; letter-spacing: -.01em; color: #0B1B33; max-width: 1300px; }
    .d-co i { width: 8px; border-radius: 8px; background: linear-gradient(#2563EB,#7C3AED); flex: none; }
    .d-co small { display: block; font-size: 29px; font-weight: 600; color: #5B6B86; margin-top: 4px; }
""", f"""
    <div id="d-top"><div id="d-lab"><img src="assets/logo.svg" alt="" />UniDocAI</div><div id="d-steps">{steps}</div></div>
    <div id="d-frame">
      <div id="d-cam">
{vids}
      </div>
{cos}
    </div>
""", "\n    ".join(js4))

# ---------------- S5 difference (14 s)
rows = [("Rəqəmi təxmin edir", "Rəqəmi datadan hesablayır"), ("Mənbə göstərmir", "Hər iddia → orijinal qeyd"), ("Ya mətn, ya cədvəl", "Excel, PDF, SQL — birlikdə"), ("Bilmədikdə uydurur", "Sübut yoxdursa: “bilmirəm”")]
rhtml = "".join(f'<div class="e-r" id="e-r{i}"><div class="e-l"><span class="e-x">{ICON["x"]}</span><span class="e-lt">{a}</span></div><div class="e-ar">→</div><div class="e-g card"><span class="e-v">{ICON["check"]}</span>{b}</div></div>' for i, (a, b) in enumerate(rows))
s5 = scene("s5", """
    #e-head { position: absolute; left: 150px; top: 100px; }
    #e-cols { position: absolute; left: 150px; right: 150px; top: 290px; display: flex; font-size: 30px; font-weight: 800; letter-spacing: .1em; color: #8392AB; }
    #e-cols div:first-child { width: 700px; } #e-cols div:last-child { margin-left: 120px; color: #2563EB; }
    #e-rows { position: absolute; left: 150px; right: 150px; top: 350px; display: flex; flex-direction: column; gap: 22px; }
    .e-r { display: flex; align-items: center; }
    .e-l { width: 700px; display: flex; align-items: center; gap: 20px; font-size: 40px; color: #8392AB; font-weight: 600; position: relative; }
    .e-x { width: 50px; height: 50px; border-radius: 50%; background: #FEE2E2; color: #DC2626; display: flex; align-items: center; justify-content: center; flex: none; }
    .e-x svg, .e-v svg { width: 28px; height: 28px; }
    .e-ar { width: 120px; text-align: center; font-size: 44px; color: #93C5FD; }
    .e-g { flex: 1; display: flex; align-items: center; gap: 20px; padding: 26px 32px; font-size: 42px; font-weight: 800; border-color: #BFD3FB; }
    .e-v { width: 50px; height: 50px; border-radius: 50%; background: #D1FAE5; color: #059669; display: flex; align-items: center; justify-content: center; flex: none; }
""", f"""
    <div id="e-head"><div class="k">FƏRQ</div><div class="h" style="margin-top:14px">Çatbot deyil — <span class="grad">araşdırmaçı.</span></div></div>
    <div id="e-cols"><div>ADİ AI ÇATBOT</div><div>UNIDOCAI</div></div>
    <div id="e-rows">{rhtml}</div>
""", """
    blurIn("#e-head", .2, .4); tl.fromTo("#e-cols", { opacity: 0 }, { opacity: 1, duration: .4 }, .8);
    for (let i = 0; i < 4; i++) {
      const at = 1.2 + i * 1.9;
      tl.fromTo(`#e-r${i} .e-l`, { opacity: 0, x: -40 }, { opacity: 1, x: 0, duration: .5, ease: "expo.out" }, at);
      tl.fromTo(`#e-r${i} .e-ar`, { opacity: 0, x: -20 }, { opacity: 1, x: 0, duration: .4, ease: "expo.out" }, at + .45);
      tl.fromTo(`#e-r${i} .e-g`, { opacity: 0, x: 60, scale: .96 }, { opacity: 1, x: 0, scale: 1, duration: .6, ease: "expo.out" }, at + .6);
      tl.to(`#e-r${i} .e-lt`, { opacity: .55, duration: .4 }, at + .7);
    }
""")

# ---------------- S6 results (16 s)
tiles = [("16/16", "test sualı düzgün cavablandı", "acc"), ("15/17", "yeni fayl formatı avtomatik tanındı", "vi"), ("967", "avtomatik test keçir", "cy"), ("0", "yanlış birləşdirmə", "gr")]
th = "".join(f'<div class="card f-t" id="f-t{i}"><div class="f-n {c}">{n}</div><div class="f-l">{l}</div></div>' for i, (n, l, c) in enumerate(tiles))
s6 = scene("s6", """
    #f-head { position: absolute; left: 150px; top: 100px; }
    #f-tiles { position: absolute; left: 150px; right: 150px; top: 320px; display: flex; gap: 30px; }
    .f-t { flex: 1; padding: 44px 36px; }
    .f-n { font-size: 116px; font-weight: 800; letter-spacing: -.045em; line-height: 1; }
    .f-l { font-size: 33px; font-weight: 600; margin-top: 18px; line-height: 1.25; color: #334155; }
    #f-badge { position: absolute; left: 150px; top: 640px; display: inline-flex; align-items: center; gap: 12px; padding: 10px 20px; border-radius: 12px; background: #D1FAE5; color: #047857; font-size: 28px; font-weight: 800; letter-spacing: .06em; }
    #f-badge svg { width: 26px; height: 26px; }
    #f-proj { position: absolute; left: 150px; right: 150px; top: 760px; display: flex; align-items: center; gap: 34px; padding: 34px 44px; border-radius: 28px; background: #FFFBEB; border: 2px dashed #FBBF24; }
    #f-proj b { flex: none; padding: 10px 20px; border-radius: 12px; background: #F59E0B; color: #fff; font-size: 28px; font-weight: 800; letter-spacing: .08em; }
    #f-proj div { font-size: 40px; font-weight: 700; letter-spacing: -.01em; }
    #f-proj small { font-size: 30px; color: #92400E; font-weight: 600; margin-left: 10px; }
""", f"""
    <div id="f-head"><div class="k">NƏTİCƏLƏR</div><div class="h" style="margin-top:14px">Ölçülüb. <span class="gr">Təsdiqlənib.</span></div></div>
    <div id="f-tiles">{th}</div>
    <div id="f-badge">{ICON['check']} ÖLÇÜLMÜŞ NƏTİCƏLƏR · DEKABR 2026</div>
    <div id="f-proj"><b>PROQNOZ</b><div>Bir araşdırma: saatlar → dəqiqələr <small>≈ ayda 80 saat mühəndis vaxtı</small></div></div>
""", """
    blurIn("#f-head", .2, .4);
    up(".f-t", .9, .35);
    tl.fromTo(".f-n", { scale: .6, opacity: 0 }, { scale: 1, opacity: 1, duration: .6, stagger: .35, ease: "back.out(1.6)" }, 1.0);
    tl.fromTo("#f-badge", { opacity: 0 }, { opacity: 1, duration: .4 }, 3.0);
    up("#f-proj", 9.0);
""")

# ---------------- S7 close (14 s)
s7 = scene("s7", """
    #g-a { position: absolute; inset: 0; }
    #g-head { position: absolute; left: 150px; top: 100px; }
    #g-line { position: absolute; left: 300px; right: 300px; top: 520px; height: 6px; border-radius: 6px; background: linear-gradient(90deg,#059669,#2563EB,#7C3AED); transform-origin: left center; }
    .g-n { position: absolute; top: 480px; width: 420px; margin-left: -210px; text-align: center; }
    .g-d { width: 86px; height: 86px; margin: 0 auto; border-radius: 50%; background: #fff; border: 6px solid #2563EB; box-shadow: 0 12px 30px rgba(37,99,235,.25); }
    .g-w { font-size: 30px; font-weight: 800; letter-spacing: .1em; margin-top: 26px; color: #2563EB; }
    .g-n h3 { font-size: 46px; font-weight: 800; margin-top: 8px; letter-spacing: -.02em; }
    .g-n p { font-size: 30px; color: #5B6B86; margin-top: 8px; line-height: 1.3; }
    #g-b { position: absolute; inset: 0; display: flex; flex-direction: column; align-items: center; justify-content: center; }
    #g-logo { width: 170px; height: 170px; filter: drop-shadow(0 24px 50px rgba(79,70,229,.35)); }
    #g-s1, #g-s2 { font-size: 112px; font-weight: 800; letter-spacing: -.045em; line-height: 1.05; }
    #g-s1 { margin-top: 44px; }
    #g-who { margin-top: 56px; font-size: 36px; font-weight: 600; color: #5B6B86; }
""", """
    <div id="g-a">
      <div id="g-head"><div class="k">NÖVBƏTİ ADDIM</div><div class="h" style="margin-top:14px">Prototipdən <span class="grad">zavoda.</span></div></div>
      <div id="g-line"></div>
      <div class="g-n" id="g-n1" style="left:300px"><div class="g-d" style="border-color:#059669"></div><div class="g-w" style="color:#059669">İNDİ</div><h3>İşlək məhsul</h3><p>fayllar, SQL və API qoşulması</p></div>
      <div class="g-n" id="g-n2" style="left:960px"><div class="g-d"></div><div class="g-w">SONRA</div><h3>Zavodda pilot</h3><p>real xətt, real data</p></div>
      <div class="g-n" id="g-n3" style="left:1620px"><div class="g-d" style="border-color:#7C3AED"></div><div class="g-w" style="color:#7C3AED">MİQYAS</div><h3>On-prem</h3><p>MES, ERP, CMMS inteqrasiyası</p></div>
    </div>
    <div id="g-b">
      <img id="g-logo" src="assets/logo.svg" alt="" />
      <div id="g-s1">Disconnected data.</div>
      <div id="g-s2" class="grad">Connected intelligence.</div>
      <div id="g-who">Orxan Nuriyev · UniDocAI</div>
    </div>
""", """
    tl.set("#g-b", { opacity: 0 }, 0);
    blurIn("#g-head", .2, .4);
    tl.fromTo("#g-line", { scaleX: 0 }, { scaleX: 1, duration: 2.2, ease: "power2.inOut" }, .7);
    [1,2,3].forEach((n, i) => { tl.fromTo(`#g-n${n} .g-d`, { scale: 0 }, { scale: 1, duration: .5, ease: "back.out(2)" }, .8 + i * 1.0); up(`#g-n${n} .g-w, #g-n${n} h3, #g-n${n} p`, 1.0 + i * 1.0, .08, .5); });
    tl.to("#g-a", { opacity: 0, filter: "blur(16px)", scale: .96, duration: .5, ease: "power3.in" }, 5.8);
    tl.set("#g-b", { opacity: 1 }, 6.3);
    tl.fromTo("#g-logo", { opacity: 0, scale: .3, rotate: -40 }, { opacity: 1, scale: 1, rotate: 0, duration: .9, ease: "back.out(1.5)" }, 6.3);
    tl.fromTo("#g-s1", { opacity: 0, y: 50, filter: "blur(14px)" }, { opacity: 1, y: 0, filter: "blur(0px)", duration: .6, ease: "expo.out" }, 6.9);
    tl.fromTo("#g-s2", { opacity: 0, y: 50, filter: "blur(14px)" }, { opacity: 1, y: 0, filter: "blur(0px)", duration: .6, ease: "expo.out" }, 7.4);
    tl.fromTo("#g-who", { opacity: 0 }, { opacity: 1, duration: .6 }, 8.4);
""")

SC = [("s1", 0, 12), ("s2", 12, 16), ("s3", 28, 8), ("s4", 36, 70), ("s5", 106, 14), ("s6", 120, 16), ("s7", 136, 14)]
for sid, html in [("s1", s1), ("s2", s2), ("s3", s3), ("s4", s4), ("s5", s5), ("s6", s6), ("s7", s7)]:
    (ROOT / "compositions" / f"{sid}.html").write_text(html)
hosts = "\n".join(f'      <div id="{s}" data-composition-id="{s}" data-composition-src="compositions/{s}.html" data-start="{a}" data-duration="{d}" data-track-index="1" data-track-kind="graphics" data-width="1920" data-height="1080"></div>' for s, a, d in SC)
vo = "\n".join(f'      <audio id="{v["id"]}" class="clip" src="audio/vo/{v["id"]}.mp3" data-start="{v["at"]}" data-track-index="3" data-volume="1"></audio>' for v in SEG["vo"])
(ROOT / "index.html").write_text(f"""<!doctype html>
<html lang="az">
  <head>
    <meta charset="UTF-8" />
    <meta name="viewport" content="width=1920, height=1080" />
    <script src="https://cdn.jsdelivr.net/npm/gsap@3.15.0/dist/gsap.min.js"></script>
    <style>
{FONTS}
      * {{ margin: 0; padding: 0; box-sizing: border-box; }}
      html, body {{ margin: 0; width: 1920px; height: 1080px; overflow: hidden; background: #F3F7FE; }}
      #root {{ width: 100%; height: 100%; font-family: "Archivo", sans-serif; }}
      #ground {{ position: absolute; inset: 0; background: radial-gradient(1100px 700px at 78% 12%, #E0EBFF 0%, rgba(224,235,255,0) 70%), radial-gradient(900px 600px at 10% 95%, #EDE7FF 0%, rgba(237,231,255,0) 70%), #F6F9FF; }}
      #dots {{ position: absolute; inset: 0; background-image: radial-gradient(rgba(37,99,235,.10) 1.6px, transparent 1.6px); background-size: 40px 40px; }}
    </style>
  </head>
  <body>
    <div id="root" data-composition-id="main" data-start="0" data-duration="150" data-width="1920" data-height="1080">
      <div id="ground"></div><div id="dots"></div>
{hosts}
{vo}
    </div>
    <script>
      const tl = gsap.timeline({{ paused: true }});
      tl.fromTo("#dots", {{ backgroundPosition: "0px 0px" }}, {{ backgroundPosition: "0px -400px", duration: 150, ease: "none" }}, 0);
      window.__timelines["main"] = tl;
    </script>
  </body>
</html>
""")
print("built")

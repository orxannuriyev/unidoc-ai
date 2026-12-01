"""Generic, multilingual document builders driven by the simulation state.

Builders return ``[(heading, body)]`` where body is HTML (PDF) or Markdown (shift logs).
Numbers are taken from the simulated world, so documents agree with the structured
data -- unless a Contradiction scenario explicitly overrides a value.
"""
from __future__ import annotations

from datetime import date, datetime, timedelta
from typing import Any, Callable

import numpy as np
import pandas as pd

from ..documents import esc, table
from ..sim import SimState, unit_to_c

L: dict[str, dict[str, str]] = {
    "en": dict(summary="1. Summary", timeline="2. Timeline (local time)", cause="3. Root cause",
               impact="4. Impact", actions="5. Corrective and preventive actions", sensor="6. Sensor evidence",
               time="Time", event="Event", action="Action", owner="Owner", due="Due", day="Day (local)",
               max="Daily max", status="Status", open_="Open", done="Done", ref="Document reference",
               prepared="Prepared by", approved="Approved by", date="Date", site="Site", line="Line(s)",
               asset="Asset", wo="Work order", dur="Line downtime"),
    "az": dict(summary="1. Xülasə", timeline="2. Xronologiya (yerli vaxt)", cause="3. Kök səbəb",
               impact="4. Təsir", actions="5. Düzəldici və qabaqlayıcı tədbirlər", sensor="6. Sensor sübutları",
               time="Vaxt", event="Hadisə", action="Tədbir", owner="Məsul", due="Müddət", day="Gün (yerli)",
               max="Günlük maksimum", status="Status", open_="Açıq", done="Tamamlanıb", ref="Sənəd nömrəsi",
               prepared="Hazırladı", approved="Təsdiq etdi", date="Tarix", site="Müəssisə", line="Xətt(lər)",
               asset="Avadanlıq", wo="İş sifarişi", dur="Xəttin dayanma müddəti"),
    "ru": dict(summary="1. Краткое описание", timeline="2. Хронология (местное время)", cause="3. Коренная причина",
               impact="4. Последствия", actions="5. Корректирующие и предупреждающие меры",
               sensor="6. Данные датчиков", time="Время", event="Событие", action="Мера", owner="Ответственный",
               due="Срок", day="День (местн.)", max="Суточный максимум", status="Статус", open_="Открыто",
               done="Выполнено", ref="Номер документа", prepared="Подготовил", approved="Утвердил", date="Дата",
               site="Площадка", line="Линия(и)", asset="Оборудование", wo="Наряд-заказ", dur="Простой линии"),
}


# ------------------------------------------------------------------ lookups
def failure_ctx(st: SimState, sid: str) -> dict[str, Any]:
    spec = st.spec
    f = st.failures[st.failures.scenario == sid].iloc[0]
    eq = spec.eq(f.equipment_id)
    site = spec.site_of_eq(eq.equipment_id)
    off = timedelta(hours=site.tz_offset_h)
    dt = st.downtime[(st.downtime.failure_key == f.failure_key)]
    wo = st.work_orders[st.work_orders.failure_key == f.failure_key].iloc[0]
    return dict(f=f, eq=eq, site=site, off=off, start=f.start + off, end=f.end + off, dur=int(f.duration_min),
                lines=[spec.line(x) for x in dt.line_id.tolist()], downtime=dt, wo=wo,
                wo_created=wo.created + off, wo_started=wo.started + off,
                wo_completed=(wo.completed_true + off) if wo.completed_true is not None else None)


def daily_max(st: SimState, sensor_id: str, days: list[date], off_h: int) -> list[tuple[date, float | None]]:
    r = st.sensor_readings
    r = r[(r.sensor_id == sensor_id) & (~r.glitch) & (~r.in_gap)]
    loc = r.ts + pd.Timedelta(hours=off_h)
    out = []
    for d in days:
        m = loc.dt.date == d
        if m.any():
            unit = r.unit.iloc[0]
            out.append((d, round(float(unit_to_c(r.value[m].max(), unit)), 1)))
        else:
            out.append((d, None))
    return out


def value_at(st: SimState, sensor_id: str, local: datetime, off_h: int) -> float | None:
    r = st.sensor_readings
    r = r[(r.sensor_id == sensor_id) & (~r.glitch)]
    t = pd.Timestamp(local - timedelta(hours=off_h)).floor("h")
    m = r.ts == t
    if not m.any():
        return None
    return round(float(unit_to_c(r.value[m].iloc[0], r.unit.iloc[0])), 1)


def lost_units(st: SimState, sid: str) -> tuple[int, str | None]:
    info = st.counterfactual.get(sid)
    if info:
        return sum(info["lost_good_by_day"].values()), info["product_id"]
    c = failure_ctx(st, sid)
    a, b = c["f"].start, c["f"].end
    tot = 0
    prod = None
    for r in st.runs[st.runs.line_id.isin([ln.line_id for ln in c["lines"]])].itertuples():
        ov = max(0.0, (min(b, r.end) - max(a, r.start)).total_seconds() / 60)
        if ov > 0 and r.run_time_min > 0:
            tot += int(round(ov * r.good_qty / r.run_time_min))
            prod = r.product_id
    return tot, prod


# ------------------------------------------------------------------ builders
def incident_report(sid: str, lang: str, doc_no: str, *, stated_duration: int | None = None,
                    actions: list[tuple[str, str, str]] = (), extra_cause: str = "", author: str = "",
                    approver: str = "", sensor_measure: str | None = "vibration",
                    customer_note: str = "") -> Callable[[SimState], list[tuple[str, str]]]:
    t = L[lang]

    def build(st: SimState) -> list[tuple[str, str]]:
        spec = st.spec
        c = failure_ctx(st, sid)
        eq, site = c["eq"], c["site"]
        dur = stated_duration if stated_duration is not None else c["dur"]
        end = c["start"] + timedelta(minutes=dur)
        lines = ", ".join(f"{ln.name} ({ln.line_id})" for ln in c["lines"])
        meta = table([t["ref"], t["date"], t["site"], t["asset"], t["line"], t["wo"]],
                     [[doc_no, c["start"].strftime("%d.%m.%Y"), site.name, f"{eq.name} ({eq.equipment_id})", lines,
                       c["wo"].wo_id]])
        h = dur / 60.0
        if lang == "en":
            summ = (f"<p>On {c['start']:%d %B %Y} at {c['start']:%H:%M} local time, {esc(eq.name)} "
                    f"({esc(eq.equipment_id)}, shop-floor name \"{esc(eq.local_name)}\") at {esc(site.name)} "
                    f"stopped: {esc(c['f'].failure_mode.lower())}. Dependent line(s) {esc(lines)} stopped "
                    f"immediately. Production resumed at {end:%H:%M}. Total line downtime: approximately "
                    f"{h:.1f} hours ({dur} minutes).</p>")
        elif lang == "az":
            summ = (f"<p>{c['start']:%d.%m.%Y} tarixində yerli vaxtla {c['start']:%H:%M}-da {esc(site.name)} "
                    f"müəssisəsində {esc(eq.name)} ({esc(eq.equipment_id)}, \"{esc(eq.local_name)}\") dayandı: "
                    f"{esc(c['f'].failure_mode)}. Asılı xətt(lər) {esc(lines)} dərhal dayandı. İstehsal "
                    f"{end:%H:%M}-da bərpa olundu. Xəttin ümumi dayanma müddəti: təxminən {h:.1f} saat "
                    f"({dur} dəqiqə).</p>")
        else:
            summ = (f"<p>{c['start']:%d.%m.%Y} в {c['start']:%H:%M} по местному времени на площадке "
                    f"{esc(site.name)} остановилось оборудование {esc(eq.name)} ({esc(eq.equipment_id)}, "
                    f"«{esc(eq.local_name)}»): {esc(c['f'].failure_mode)}. Зависимые линии {esc(lines)} "
                    f"остановились сразу. Производство возобновлено в {end:%H:%M}. Общий простой линии: "
                    f"около {h:.1f} ч ({dur} мин).</p>")
        tl = []
        pre = next((p for p in st.precursors if p["scenario"] == sid), None)
        if pre:
            d0 = (pd.Timestamp(pre["t_fail"]) - pd.Timedelta(days=pre["days"]) + c["off"]).to_pydatetime()
            tl.append([f"{d0:%d.%m} ~{d0:%H}:00", {"en": f"{pre['measure'].capitalize()} trend starts rising "
                                                         "(historian; no alarm)",
                                                   "az": "Sensor trendi artmağa başlayır (alarm yoxdur)",
                                                   "ru": "Начинается рост тренда датчика (без аварийного сигнала)"}[
                lang]])
        tl.append([f"{c['start']:%d.%m %H:%M}", {"en": "Trip / stop of the asset; line stops",
                                                  "az": "Avadanlıq dayandı; xətt dayandı",
                                                  "ru": "Отключение оборудования; линия остановлена"}[lang]])
        tl.append([f"{c['wo_created']:%d.%m %H:%M}", {"en": f"Corrective work order {c['wo'].wo_id} created",
                                                      "az": f"Düzəldici iş sifarişi {c['wo'].wo_id} yaradıldı",
                                                      "ru": f"Создан наряд-заказ {c['wo'].wo_id}"}[lang]])
        tl.append([f"{c['wo_started']:%d.%m %H:%M}", {"en": "Maintenance team on site, diagnosis started",
                                                      "az": "Texniki xidmət komandası yerində, diaqnostika",
                                                      "ru": "Ремонтная бригада на месте, диагностика"}[lang]])
        tl.append([f"{end:%d.%m %H:%M}", {"en": "Line restarted, first-off quality check passed",
                                          "az": "Xətt yenidən işə salındı, ilk məhsul yoxlaması keçdi",
                                          "ru": "Линия запущена, контроль первой продукции пройден"}[lang]])
        cause = f"<p>{esc(c['f'].documented_cause or c['f'].failure_mode)}. {esc(extra_cause)}</p>"
        lost, prod = lost_units(st, sid)
        uom = spec.product(prod).uom if prod else "units"
        uom = uom + ("s" if uom in ("case", "pc", "box", "pack") and lost != 1 else "")
        if lang == "en":
            imp = (f"<p>Estimated lost good output: approximately {lost:,} {uom} of {esc(prod)} "
                   f"(line good-output rate x downtime within the affected shifts). {esc(customer_note)}</p>")
        elif lang == "az":
            imp = (f"<p>Təxmini itirilmiş yararlı məhsul: təxminən {lost:,} {uom} ({esc(prod)}). "
                   f"{esc(customer_note)}</p>")
        else:
            imp = (f"<p>Оценка потерянного годного выпуска: около {lost:,} {uom} ({esc(prod)}). "
                   f"{esc(customer_note)}</p>")
        acts = table([t["action"], t["owner"], t["due"], t["status"]],
                     [[a, o, d, t["open_"]] for a, o, d in actions]) if actions else ""
        out = [("", meta), (t["summary"], summ), (t["timeline"], table([t["time"], t["event"]], tl)),
               (t["cause"], cause), (t["impact"], imp), (t["actions"], acts)]
        if pre and sensor_measure:
            sens = st.sensors[(st.sensors.equipment_id == eq.equipment_id) & (st.sensors.measure == sensor_measure)]
            if len(sens):
                sid_ = sens.sensor_id.iloc[0]
                days = [(c["start"] - timedelta(days=k)).date() for k in range(5, -1, -1)]
                vals = daily_max(st, sid_, days, site.tz_offset_h)
                canon_unit = {"vibration": "mm/s", "temperature": "°C", "pressure": "bar", "current": "A"}[
                    sensor_measure]
                lim = sens.normal_max.iloc[0]
                note = {"en": f"<p>Sensor {sid_}; alarm limit {lim} {canon_unit}. Values from the plant historian "
                              "(canonical units).</p>",
                        "az": f"<p>Sensor {sid_}; həyəcan həddi {lim} {canon_unit}.</p>",
                        "ru": f"<p>Датчик {sid_}; аварийный предел {lim} {canon_unit}.</p>"}[lang]
                out.append((t["sensor"], note + table([t["day"], f"{t['max']} ({canon_unit})"],
                                                      [[d.strftime("%d.%m.%Y"), "-" if v is None else v]
                                                       for d, v in vals])))
        sig = table([t["prepared"], t["approved"]], [[author, approver]])
        out.append(("", sig))
        return out

    return build


def quality_incident(sid: str, lang: str, doc_no: str, *, moisture: str, limit: str, actions: list[tuple[str, str, str]],
                     author: str, approver: str) -> Callable[[SimState], list[tuple[str, str]]]:
    t = L[lang]

    def build(st: SimState) -> list[tuple[str, str]]:
        spec = st.spec
        sp = next(s for s in spec.scenarios.lot_spikes if s.sid == sid)
        ln = spec.line(sp.line_id)
        ins = st.inspections[st.inspections.line_id == sp.line_id]
        win = ins[(ins.local_date >= sp.start) & (ins.local_date <= sp.end)]
        prev_start = sp.start - timedelta(days=30)
        base = ins[(ins.local_date >= prev_start) & (ins.local_date < sp.start)]
        r_win = win.defect_qty.sum() / win.inspected_qty.sum() * 100
        r_base = base.defect_qty.sum() / base.inspected_qty.sum() * 100
        nb = st.runs[(st.runs.line_id == sp.line_id) & (st.runs.material_lot == sp.lot_id)].batch_id.nunique()
        meta = table([t["ref"], t["date"], t["line"]], [[doc_no, f"{sp.end + timedelta(days=1):%d.%m.%Y}",
                                                          f"{ln.name} ({ln.line_id})"]])
        if lang == "az":
            summ = (f"<p>{sp.start:%d.%m.%Y} - {sp.end:%d.%m.%Y} dövründə {esc(ln.name)} xəttində "
                    f"\"{esc(sp.defect_type)}\" qüsurlarının kəskin artımı müşahidə olundu. Laboratoriya (LIMS) "
                    f"nəticələrinə görə qüsur faizi {r_win:.2f}% olmuşdur (əvvəlki 30 gündə {r_base:.2f}%). "
                    f"Bu dövrdə istifadə olunan xammal partiyası: {esc(sp.lot_id)}, təchizatçı: "
                    f"{esc(sp.supplier)}. Partiyadan istehsal olunan məhsul partiyalarının sayı: {nb}.</p>")
            cause = (f"<p>{esc(sp.documented_cause)}. Partiyanın nəmlik ölçməsi {moisture} (icazə verilən maksimum "
                     f"{limit}). Qurutma rejimi standart idi və nəmliyi kifayət qədər azaltmadı.</p>")
            imp = "<p>Qüsurlu borular ayrılıb təcrid olundu; müştəriyə göndərilmiş məhsulda şikayət qeydə alınmayıb.</p>"
        elif lang == "ru":
            summ = (f"<p>В период {sp.start:%d.%m.%Y} - {sp.end:%d.%m.%Y} на линии {esc(ln.name)} резко выросла "
                    f"доля дефекта «{esc(sp.defect_type)}». По данным лаборатории доля дефектов {r_win:.2f}% "
                    f"(за предыдущие 30 дней {r_base:.2f}%). Использованная партия сырья: {esc(sp.lot_id)}, "
                    f"поставщик: {esc(sp.supplier)}. Количество выпущенных партий продукции: {nb}.</p>")
            cause = f"<p>{esc(sp.documented_cause)}. Измерение: {moisture} (допуск {limit}).</p>"
            imp = "<p>Несоответствующая продукция изолирована; рекламаций от клиентов не зарегистрировано.</p>"
        else:
            summ = (f"<p>Between {sp.start:%d.%m.%Y} and {sp.end:%d.%m.%Y} line {esc(ln.name)} showed a sharp rise "
                    f"of \"{esc(sp.defect_type)}\" defects. LIMS defect rate {r_win:.2f}% (previous 30 days "
                    f"{r_base:.2f}%). Material lot in use: {esc(sp.lot_id)} from {esc(sp.supplier)}; "
                    f"{nb} product batches made from it.</p>")
            cause = f"<p>{esc(sp.documented_cause)}. Measured: {moisture} (limit {limit}).</p>"
            imp = "<p>Nonconforming product quarantined; no customer complaints recorded.</p>"
        acts = table([t["action"], t["owner"], t["due"], t["status"]], [[a, o, d, t["done"]] for a, o, d in actions])
        num = {k: t[k].split(". ", 1)[-1] for k in ("cause", "impact", "actions")}
        return [("", meta), (t["summary"], summ), ("2. " + num["cause"], cause), ("3. " + num["impact"], imp),
                ("4. " + num["actions"], acts),
                ("", table([t["prepared"], t["approved"]], [[author, approver]]))]

    return build


def static(sections: list[tuple[str, str]]) -> Callable[[SimState], list[tuple[str, str]]]:
    return lambda st: sections


def html_list(items: list[str]) -> str:
    return "<ul>" + "".join(f"<li>{esc(i)}</li>" for i in items) + "</ul>"


def paras(*ps: str) -> str:
    return "".join(f"<p>{esc(p)}</p>" for p in ps)


def checklist_appendix(title: str, rows: list[tuple[str, str, str]], lang: str = "en") -> tuple[str, str]:
    """Long inspection checklist table (makes manuals realistic multi-page documents)."""
    hdr = {"en": ["#", "Check point", "Method", "Acceptance criterion", "OK / Not OK"],
           "az": ["#", "Yoxlama nöqtəsi", "Üsul", "Qəbul meyarı", "Uyğun / Uyğun deyil"],
           "ru": ["#", "Точка контроля", "Метод", "Критерий", "Норма / Не норма"]}[lang]
    return title, table(hdr, [[i + 1, a, b, c, ""] for i, (a, b, c) in enumerate(rows)])


def revision_history(rows: list[tuple[str, str, str]], lang: str = "en") -> tuple[str, str]:
    hdr = {"en": ["Revision", "Date", "Change"], "az": ["Versiya", "Tarix", "Dəyişiklik"],
           "ru": ["Редакция", "Дата", "Изменение"]}[lang]
    title = {"en": "Revision history", "az": "Versiya tarixçəsi", "ru": "История изменений"}[lang]
    return title, table(hdr, [list(r) for r in rows])

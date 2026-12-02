# UniDocAI — natiq mətni (2:30)

Video: `out/unidocai-pitch.mp4`. Kliker üçün səhnələr: `out/unidocai-scenes/scene-01…07.mp4`.
**Səhnə 4-də (0:36–1:46) səsləndirmə özü danışır, sən susursan.** Qalan hissələri sən danışırsan, təxminən 80 saniyə.

Sakit və aydın danış. **Qalın** sözləri vurğula.

---

### 1 · 0:00–0:12 · "Xətt dayandı"
> Təsəvvür edin: səhər saat altı qırxda istehsal xətti dayanır. **Yeddi saatdan çox.**
> Ən acısı odur ki, səbəb artıq datada idi. Sadəcə **beş ayrı fayla** dağılmışdı.

### 2 · 0:12–0:28 · "Data var. Cavab yoxdur."
> Demək olar ki, hər zavodda belədir. Data var: MES-də, ERP-də, təmir jurnalında, PDF hesabatlarda.
> Amma rəhbər "niyə?" soruşanda kimsə saatlarla faylları **əl ilə** birləşdirir. Qərar gecikir, nasazlıq təkrarlanır.
> *(rəqəmlər çıxanda)* Dünyanın ən böyük 500 şirkəti bu səbəbdən ildə **1,4 trilyon dollar** itirir.

### 3 · 0:28–0:36 · UniDocAI
> Biz UniDocAI-ı məhz bunun üçün qurduq. Sual verirsiniz, cavabı **sübutu ilə birlikdə** alırsınız.
> Gəlin, göstərim.

### 4 · 0:36–1:46 · Məhsul (səsləndirmə danışır)
*Sən susursan, səsləndirmə və ekran özü danışır.* Səsləndirmə bunları deyir:
Necə işləyir → "Dünən istehsal niyə dayandı?" sualı → cavab (455 dəqiqə, kompressor) → orijinal sənəd → biznes təsiri (6 846 ədəd, 31 850 manat) → Ümumi baxış, Əlaqələr, insan təsdiqi.

### 5 · 1:46–2:00 · Fərq
> Bəs adi çatbotdan nə ilə fərqlənir? Çatbot rəqəmi **təxmin edir**.
> UniDocAI isə rəqəmi **hesablayır** və hər iddianı orijinal qeydə bağlayır. Sübut yoxdursa, açıq deyir: **"bilmirəm"**.

### 6 · 2:00–2:16 · Nəticələr
> Bunu ölçmüşük. Test suallarının **hamısı düzgün** cavablandı.
> Sistem heç görmədiyi alman və türk dilli SAP fayllarında **17 cədvəldən 15-ni** özü tanıdı.
> Gözləntimiz budur ki, hər araşdırma **saatlardan dəqiqələrə** enəcək.

### 7 · 2:16–2:30 · Final
> Məhsul artıq işləyir. Növbəti addım real zavodda pilotdur.
> Çünki dağınıq data artıq problem olmamalıdır.
> **Disconnected data. Connected intelligence.** Təşəkkür edirəm.

---

## Münsiflərin ola biləcək sualları
- **Dəqiqlik?** 16 test sualından 16-sı (Standart rejim), AI rejimində 15/16. Sitatların 16/16-sı doğrudur.
- **AI səhv etsə?** Hər iddia sübutla yoxlanır, sübut yoxdursa sistem "bilmirəm" deyir. Şübhəli adlar insan təsdiqinə gedir.
- **Quraşdırma?** Fayl yükləməklə, ya da yalnız oxuyan SQL/API qoşulması ilə. Sistem heç vaxt geri yazmır.
- **Demo datası?** Demo üçün real zavod strukturunda qurulmuş nümunə datasıdır. Pilotda real data ilə ölçəcəyik.

## Rəqəmlərin mənbələri
$1,4T: Siemens, True Cost of Downtime 2024 · 68%: Seagate/IDC Rethink Data · 16/16, 15/16: `eval/results/live_*_2026-12-02.json` · 15/17: `data/blind/measurement/blind_ai_2026-12-02.json` · 967: `pytest`, 02.12.2026 · "saatlar → dəqiqələr", "≈80 saat/ay": proqnoz, ekranda "PROQNOZ" kimi yazılıb.

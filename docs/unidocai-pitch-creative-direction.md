# UniDocAI pitch videosu — yaradıcı istiqamət

**Format:** 2:45, 1920×1080, 30 fps. Səhnə arxasında oynayır, Orxan canlı danışır, videoda səs yoxdur. Yalnız sakit musiqi və SFX var (−19 LUFS). Səssiz versiyası da hazırlanıb.

**Hekayə xətti:** münsiflərin 4 sualı ("Pitch to Win" keynote): problem realdırmı → həll işləyirmi → dəyər varmı → çatdıra bilərikmi. Strukturu hakatonun 04 nömrəli çağırışı ("Dünən istehsal niyə dayandı?") ilə eyni qurdum. Video bir hadisə ilə açılır və həmin hadisə real tətbiqdə həll olunur.

| # | Səhnə | Vaxt | Məqsəd |
|---|---|---|---|
| 1 | Hook | 13 s | Konkret hadisə: Xətt 1, 455 dəq, siqnal 15,7 saat əvvəl 5 ayrı faylda |
| 2 | Problem | 23 s | Kim əziyyət çəkir, əl ilə iş axını, nəticələr; mənbəli qlobal rəqəmlər |
| 3 | Həll | 12 s | Bir cümlə: sual → cavab → sübut |
| 4 | Demo | 58 s | Real ekran yazısı: sual → kök səbəb → orijinal PDF → biznes təsiri |
| 5 | Texnologiya + fərq | 23 s | Arxitektura və qaydalar; çatbot / RAG / əl ilə hesabat / BI ilə müqayisə |
| 6 | Sübut + dəyər | 21 s | Yaşıl panel: ölçülənlər. Sarı panel: proqnoz (fərziyyə kimi işarələnib) |
| 7 | Yol xəritəsi + final | 15 s | İndi / pilot / miqyas → "Dağınıq data. Əlaqəli zəka." |

**Vizual sistem:** tünd göy fon (proyektor kontrastı üçün), tətbiqin öz şrifti Archivo, loqo rəngləri (#3B82F6 → #8B5CF6, cyan #22D3EE). Status rəngləri məna daşıyır: qırmızı = itki, yaşıl = təsdiqlənib, sarı = proqnoz və ya diqqət. Emoji, "parlayan beyin" və təsadüfi hissəciklər yoxdur. Əsas mətn ≥ 28 px, başlıqlar 68–132 px.

**Demo qaydaları:** UniDocAI-nin real işləyən versiyası (localhost, AI rejimi) Playwright ilə 1920×1080-də yazılıb, kursor görünür. Gözləmə hissələri kəsilib və ekranda "real vaxt 43 s · videoda qısaldılıb" yazılıb. Kamera yalnız yaxınlaşdırır, UI-yə heç nə əlavə olunmayıb. "Sintetik demo data" nişanı bütün demo boyu ekrandadır.

**Musiqi:** numpy ilə prosedural, 84 BPM. Hook-da tünd dron və ürək döyüntüsü, problem səhnəsində minor, həll səhnəsində major-a keçid. Demo zamanı yüngül arpecio gedir ki, nitqə mane olmasın. Finalda riser və loqo üzərində zərbə var. SFX yalnız ekrandakı hərəkətlərdədir: klik, yazı, kəsid.

**Yenidən qurmaq:** `pitch-video/` (HyperFrames layihəsi), `pitch-video/audio/make_score.py`, `pitch-video/finalize.sh`.

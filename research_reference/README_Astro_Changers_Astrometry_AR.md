# Astro Changers — WISE 0855 Astrometric Validation

## ماذا يوجد هنا؟

- `download_WISE0855_wide_controls.py` — تحميل نسختين أوسع من مشاهدتي D6 الأولى والأخيرة آليًا (اختياري لفحص متعدد النجوم).
- `WISE0855_astrometric_validation.py` — فحص محاذاة SPHEREx D6 على مصدر مرجعي ساطع، ثم مقارنة الحركة بالموقع المتوقع من SIMBAD وParallax أرضي تقريبي.
- `wise0855_timeline_motion.py` — كود تحليل FITS و ePSF السابق؛ مطلوب بجانب سكربت الفحص الجديد.
- `WISE0855_astrometric_validation.md` — تقرير إنجليزي تفصيلي يوضح القياسات والحدود العلمية.
- `WISE0855_astrometric_validation.csv` — جدول التواريخ وإحداثيات المرجع والمقارنة.
- `WISE0855_astrometric_validation.json` — مخرجات رقمية كاملة وإعدادات الاختبارات.
- `WISE0855_astrometric_validation.png` — الشكل المقارن.

## التشغيل على Windows PowerShell

ضع الملفين `.py` في مجلد `astro_changers_starter` الرئيسي، مع بقاء FITS وJSON القديمة داخل `output/timeline`.

```powershell
python -m pip install numpy scipy matplotlib
python WISE0855_astrometric_validation.py --folder output/timeline
```

سيحفظ السكربت أربعة ملفات بجانب صور FITS داخل `output/timeline` بالاسم الأساسي `WISE0855_astrometric_validation`.

## أهم النتائج من الصور الست المرفوعة

- جميع صور D6 الست تحتوي `FINAST=0`.
- وُجد مصدر مرجعي ساطع متكرر في الست صور، بإشارة نموذج ePSF تتجاوز 13.9 لكل صورة.
- تكرارية موضع هذا المرجع نحو 0.30 ثانية قوسية شرقًا و0.28 شمالًا؛ **هذا قياس لمصدر واحد وليس تقييمًا للحقل بالكامل**.
- الحركة النسبية المقاسة بين أول وآخر صورة بعد تصحيح المرجع: شرق -7.68″ وشمال +4.00″ (المقدار 8.66″ تقريبًا).
- التوقع المرجعي من SIMBAD مع Parallax أرضي تقريبي: شرق -8.19″ وشمال +0.69″ (المقدار 8.22″ تقريبًا).
- الاختلاف في المركبة الشمالية ~3.31″ يستلزم فحصًا إضافيًا.

## تحذير علمي

هذا فحص أولي فقط. مصدر المعايرة ليس له تعريف Gaia موثق حتى الآن، وهو مصدر واحد فلا يكفي لاكتشاف دوران أو تشوه WCS. نتائج WISE نفسها تأتي من قياسات ePSF بدأت قريبًا من الموضع المتوقع، ولا تعادل رصدًا مستقلاً مؤكَّدًا.

## نحتاج إيه بعد كده إن أردنا ترقية الثقة؟

- **اثنين Cutouts أكبر (10–15 arcmin)** من كاشف D6 حول نفس مركز السماء، من مشاهدتي 5 مايو 2025 و8 مايو 2026. تقدر تجيبهم تلقائيًا هكذا:
  ```powershell
  python -m pip install requests astropy
  python download_WISE0855_wide_controls.py --folder output/timeline --size-arcmin 12
  ```
  ثم أرسل ملف `output/timeline/astrometry_wide/WISE0855_wide_D6_cutouts.zip` فقط.
- مقارنة مع Gaia DR3 أو مرجع فلكي مناسب؛ ويمكن استخدام صورة مجاورة أوسع للتحقق من ثبات المصادر.
- قياس معاملات الطول الموجي الفعلية CWAVE/CBAND وفحص المصادر المتداخلة قبل تفسير تغير السطوع.

لا تحتاج لرفع ملف `timeline.rar` القديم مرة أخرى.

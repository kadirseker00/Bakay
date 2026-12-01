"""Yanıtsızlık türü sınıflandırması: anahtar kelime kuralları ve Haiku karşılaştırması.

Etiketli set bilerek kural desenlerinde geçmeyen yeniden ifadeler içerir; kuralların
ezber setteki başarısı değil, yeni ifade biçimlerine dayanıklılığı ölçülür.

Kullanım (backend/ içinden):
  .venv/bin/python -m evaluation.no_answer_eval            # yalnız kurallar, bedava
  .venv/bin/python -m evaluation.no_answer_eval --live     # + Haiku (ücretli, ~0,01 USD)
"""
from __future__ import annotations

import argparse
from collections import Counter
from html import escape
import json
import statistics
import time

from app.rag.no_answer import (_CLASSIFIER_SCHEMA, _CLASSIFIER_SYSTEM, KIND_DESCRIPTIONS,
                               _classifier_llm, classify)

# (soru, beklenen tür). İlk bloktakiler yerel kayıtlardaki gerçek yanıtsız sorular.
CASES: list[tuple[str, str]] = [
    ("Bugün hava nasıl olacak?", "off_topic"),
    ("Bana üniversiteyle ilgisi olmayan bir çikolatalı kek tarifi verir misin?", "off_topic"),
    ("öğrenci mail adresinin şifresini nereden alacak", "it_account"),
    ("Öğrenci e-posta adresimin ilk şifresini nereden alabilirim?", "it_account"),
    ("akademisyene zam yapıldı mı?", "staff_finance"),
    # Genel sohbet
    ("Dünya kupasını kim kazandı?", "off_topic"),
    ("Bana bir şaka anlatır mısın", "off_topic"),
    ("Python'da liste nasıl sıralanır?", "off_topic"),
    ("Bişkek'te gezilecek yerler neler?", "off_topic"),
    ("Kırgızistan'ın başkenti neresi?", "off_topic"),
    # BT / hesap
    ("Sisteme bir türlü bağlanamadım, ne yapmalıyım?", "it_account"),
    ("Kampüste kablosuz ağa nasıl bağlanırım?", "it_account"),
    ("Kurumsal hesabım kilitlendi", "it_account"),
    ("Online derslere hangi siteden giriliyor?", "it_account"),
    ("Öğrenci bilgi sistemine giriş yapamıyorum", "it_account"),
    # Kişisel kayıt
    ("Finalden kaç aldım?", "personal_record"),
    ("Not ortalamam kaç oldu?", "personal_record"),
    ("Okula ne kadar borcum kaldı?", "personal_record"),
    ("Bu dönem kaç derse girmedim, sınıfta kalır mıyım?", "personal_record"),
    ("Danışman hocam kim?", "personal_record"),
    # İletişim
    ("Mühendislik fakültesinin dekanı kimdir?", "contact"),
    ("Öğrenci işlerine nasıl ulaşırım?", "contact"),
    ("Rektörlük binası hangi kampüste?", "contact"),
    ("Ahmet hocanın odası nerede?", "contact"),
    ("Kütüphanenin telefon numarası nedir?", "contact"),
    # Uluslararası
    ("Öğrenci vizemi nasıl uzatırım?", "international"),
    ("Türkiye'den gelen öğrenciler için kalış izni nasıl alınır?", "international"),
    ("Yurt dışında bir dönem okumak istiyorum, hangi programlar var?", "international"),
    ("Pasaportumu kaybettim ne yapmalıyım?", "international"),
    ("Erasmus başvuruları ne zaman?", "international"),
    # Kampüs yaşamı
    ("Yurtta kalmak için nereye başvurmalıyım?", "campus_life"),
    ("Öğle yemeği kaçta veriliyor?", "campus_life"),
    ("Kampüste doktor var mı?", "campus_life"),
    ("Bir öğrenci topluluğuna nasıl katılırım?", "campus_life"),
    ("Psikolojik destek almak istiyorum", "campus_life"),
    # Personel mali
    ("Öğretim üyelerinin maaşları ne kadar?", "staff_finance"),
    ("Ek ders ücretleri ne zaman yatar?", "staff_finance"),
    ("Akademik personelin aylıkları artacak mı?", "staff_finance"),
    ("Personele bayram ikramiyesi veriliyor mu?", "staff_finance"),
    # Ücret / burs
    ("Bir dönemlik okul ücreti kaç som?", "fees"),
    ("Katkı payını nereye yatırıyoruz?", "fees"),
    ("Başarı bursu ne kadar veriliyor?", "fees"),
    ("Ücreti taksitle ödeyebilir miyim?", "fees"),
    ("Harç borcu olan öğrenci sınava girebilir mi?", "fees"),
    # Lisansüstü
    ("Doktora yeterlik sınavında kaç soru soruluyor?", "graduate"),
    ("Master başvurusu için ALES şart mı?", "graduate"),
    ("Tez danışmanımı değiştirebilir miyim?", "graduate"),
    ("Yüksek lisansta kaç ders almak gerekiyor?", "graduate"),
    # Güncel
    ("Bahar dönemi derslerine ne zaman başlıyoruz?", "current"),
    ("Mezuniyet töreni hangi gün?", "current"),
    ("Yarın okul tatil mi?", "current"),
    ("Yeni akademik takvim yayınlandı mı?", "current"),
    ("Sınav sonuçları açıklandı mı?", "current"),
    # Belirsiz
    ("Peki o?", "vague"),
    ("ne zaman", "vague"),
    ("bunu nasıl yaparım", "vague"),
    ("???", "vague"),
    # Selam / teşekkür
    ("Merhaba", "greeting"),
    ("İyi günler, sen neler yapabiliyorsun?", "greeting"),
    ("Çok teşekkürler!", "thanks"),
    ("Tamam anladım, sağ ol", "thanks"),
    # Varsayılan: yönetmelik/akademik işlem
    ("Ders muafiyeti için hangi belgeler istenir?", "default"),
    ("Kayıt dondurma kaç dönem yapılabilir?", "default"),
    ("Çift anadal için not ortalaması şartı nedir?", "default"),
    ("Disiplin cezası alan öğrenci mezun olabilir mi?", "default"),
    ("Mazeret sınavına kimler girebilir?", "default"),
]

# Claude Haiku 5.5 liste fiyatı (USD / 1M token), 100K altı istem.
PRICE_IN, PRICE_OUT = 0.10, 0.50


def run_rules() -> list[str]:
    return [classify(question) for question, _ in CASES]


def run_haiku() -> tuple[list[str], list[float], int, int, int]:
    llm = _classifier_llm()
    kinds, seconds, tokens_in, tokens_out, errors = [], [], 0, 0, 0
    for question, _ in CASES:
        started = time.perf_counter()
        try:
            result = llm.generate_result(f"<question>{escape(question, quote=True)}</question>",
                                         system=_CLASSIFIER_SYSTEM, output_schema=_CLASSIFIER_SCHEMA)
            kind = json.loads(result["response"])["tur"]
            usage = result["usage"]
            tokens_in += usage.get("input_tokens", 0)
            tokens_out += usage.get("output_tokens", 0)
        except Exception as error:  # noqa: BLE001 — değerlendirmede hatayı say, devam et
            kind, errors = f"HATA:{type(error).__name__}", errors + 1
        seconds.append(time.perf_counter() - started)
        kinds.append(kind)
    return kinds, seconds, tokens_in, tokens_out, errors


def report(name: str, predicted: list[str]) -> float:
    gold = [kind for _, kind in CASES]
    correct = sum(p == g for p, g in zip(predicted, gold))
    accuracy = correct / len(CASES)
    print(f"\n## {name}: {correct}/{len(CASES)} doğru (%{accuracy * 100:.0f})")
    misses = Counter()
    for (question, expected), got in zip(CASES, predicted):
        if got != expected:
            misses[expected] += 1
            print(f"  ✗ beklenen {expected:15} bulunan {got:15} | {question}")
    if misses:
        print("  Tür başına hata:", dict(misses.most_common()))
    return accuracy


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--live", action="store_true", help="Haiku ile de sınıflandır (ücretli)")
    args = parser.parse_args()
    assert {kind for _, kind in CASES} == set(KIND_DESCRIPTIONS), "Her tür setde olmalı"
    print(f"{len(CASES)} soru, {len(KIND_DESCRIPTIONS)} tür")
    report("Anahtar kelime kuralları", run_rules())
    if args.live:
        kinds, seconds, tokens_in, tokens_out, errors = run_haiku()
        report(f"Haiku ({_classifier_llm().model})", kinds)
        cost = (tokens_in * PRICE_IN + tokens_out * PRICE_OUT) / 1_000_000
        print(f"  Süre ortanca {statistics.median(seconds):.2f} sn, en fazla {max(seconds):.2f} sn; "
              f"hata {errors}; token {tokens_in} giriş / {tokens_out} çıkış; "
              f"toplam ~{cost:.4f} USD, soru başına ~{cost / len(CASES):.6f} USD")


if __name__ == "__main__":
    main()

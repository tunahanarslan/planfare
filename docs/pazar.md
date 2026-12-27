# Pazar

Son bakış: 27 Aralık 2026. Fiyatlar ilgili sayfalardan o gün okundu. Bu belgede müşteri görüşmesi yok; "tahmin"
yazan yerler denenmemiş varsayımdır.

## Sorun

Bulut faturasındaki hatanın çoğu bir pull request içinde başlar. İnceleyen kişi `aws_nat_gateway` satırını görür ama
yanında ne fiyat ne de yanlış bağlantı uyarısı vardır.

- AWS kendi blogunda bir örnek anlatıyor: tek bir iş 10 TB okudu ve yaklaşık 550 dolar tuttu. İki sebep vardı. S3
  gateway endpoint doğru route table'a bağlı değildi ve NAT gateway başka bir zone'daydı
  ([AWS Public Sector Blog](https://aws.amazon.com/blogs/publicsector/part-1-best-practices-for-reducing-cross-az-and-nat-gateway-charges-in-amazon-vpc/)).
  planfare'in PF001 ve PF002 kuralları tam olarak bu iki hatayı arıyor.
- FinOps Foundation'ın 2026 araştırması, ekiplerin maliyet bilgisini kurulumdan önce istediğini söylüyor
  ([SD Times](https://sdtimes.com/dev-manager/report-finops-priorities-are-shifting-left-and-expanding/)).

## Kim öder

| Kim | Neden | Ne kadar (tahmin) |
|---|---|---|
| 3 ile 30 geliştiricili, AWS ve Terraform kullanan şirket | FinOps ekibi yok, faturaya ay sonunda bakıyor | Ayda 20 ile 50 dolar, şirket başına |
| Müşterisinin AWS hesabını yöneten ajans | Her müşteride aynı hataları arıyor, raporu müşteriye gösterebilir | Ayda 50 ile 150 dolar |
| Planını dışarı veremeyen kurum (banka, sağlık, kamu) | Dış servis için satın alma ve güvenlik onayı gerekiyor | Yıllık destek sözleşmesi |

Satış cümlesi: "Planın CI'dan çıkmaz. Hesap yok, anahtar yok, fiyat tablosu deponun içinde."

## Rakipler

| Araç | Ne yapıyor | Fiyat | planfare'den farkı |
|---|---|---|---|
| [Infracost](https://www.infracost.io/pricing) | Maliyet farkı, FinOps politikaları, GitHub uygulaması | CI/CD planı ücretsiz (ayda 1.000 koşu). Cloud ayda 1.000 dolar, 10 koltuk. Ek koltuk 50 dolar ([AWS Marketplace](https://aws.amazon.com/marketplace/pp/prodview-vy3p327s7vxsw)) | 1.100'den çok kaynak, üç bulut. Fiyatı kendi sunucusundan sorar: planı değil ama kaynak özelliklerini gönderir ([SSS](https://www.infracost.io/docs/faq/)). Bütçe sınırı ücretli planda |
| [OpenInfraQuote](https://github.com/terrateamio/openinfraquote) | Plandan maliyet, fiyat dosyası bilgisayarda | Açık kaynak (MPL 2.0) | En yakın rakip. O da planı dışarı göndermiyor. Fiyat dosyası her gün yenileniyor. Ağ kuralı yok |
| [HCP Terraform](https://developer.hashicorp.com/terraform/cloud-docs/cost-estimation) | Koşunun içinde maliyet tahmini | Standard ve Premium planlarında ([Scalr'ın karşılaştırması](https://scalr.com/learning-center/terraform-cost-estimation)) | Terraform'u onların üstünde çalıştırmak gerekiyor |
| [Scalr](https://scalr.com/pricing) | Terraform platformu, maliyet için Infracost kullanıyor | Koşu başına 0,99 dolar, ayda 50 koşu ücretsiz | Platform değişikliği |
| [Spacelift](https://spacelift.io/pricing) | Terraform platformu | Starter ayda 399 dolardan başlıyor | Platform değişikliği |
| [Checkov](https://www.checkov.io/5.Policy%20Index/terraform.html) | Güvenlik kuralları (açık SSH: CKV_AWS_24) | Açık kaynak | Çok daha fazla kural. Dolar göstermiyor |

## Bizi ayıran

1. **Ağ hatası ve bedeli aynı cümlede.** "Bu route table S3 trafiğini NAT üstünden geçiriyor, 1.000 GB 52 dolar" diyen
   başka bir araç bulamadım, ama
   hepsini denemedim. Infracost'un NAT gateway sayısı için bir politikası var
   ([sayfa](https://www.infracost.io/resources/finops-policies/aws-vpc-avoiding-multiple-nat-gateways)). Maliyet araçları tutarı, güvenlik araçları açığı gösteriyor.
2. **Yeni hata ile eski hata ayrılıyor.** Yalnız bu değişikliğin getirdiği hata CI'ı kırmızı yapar.
3. **İstisnanın gerekçesi ve son tarihi zorunlu.** Tarih geçince istisna kendiliğinden biter.
4. **Her fiyat satırında AWS dosyasının adresi ve okunduğu gün yazıyor.** Fiyatı olmayan kaynak "fiyatı yok" diye çıkar.

"Plan dışarı çıkmaz" tek başına ayırmıyor: OpenInfraQuote da bunu yapıyor.

## Zayıf yanlar

- Yalnız AWS, 3 bölge, 86 fiyat. Infracost'un kapsamıyla yarışamaz.
- Yalnız liste fiyatı. Savings Plans, Reserved Instances ve özel indirim hesaba girmiyor.
- Trafik miktarını plan bilemez. NAT ve veri aktarımı için sayıyı kullanıcı yazar.
- Yalnız GitHub'da yorum yazıyor. GitLab ve Bitbucket yok.
- Infracost aynı kuralları ekleyebilir ve ücretsiz planı çoğu küçük ekibe yeter.
- AWS Marketplace'te bir Infracost kullanıcısı "ayda 250 doları her ay kurtaracağımızdan emin değiliz" diye yazmış.
  Küçük ekip için bu itiraz planfare'e de gelir.

## Gelir yolu (tahmin)

Kod ve kurallar açık kalır. Ücretli olabilecek parçalar:

- her gün yenilenen ve daha çok bölge içeren fiyat tablosu,
- bir şirketin bütün depoları için ortak ayar ve istisna listesi,
- şirkete özel kural yazımı ve destek.

## İlk deneme

Para istemeden önce öğrenilecek tek şey: kurallar gerçek planlarda işe yarayan bir hata buluyor mu?

1. GitHub'da `aws_nat_gateway` içeren 20 açık depoda planı çıkarıp kuralları çalıştır.
2. Bulunan gerçek hataları depoya bildir, kaçının kabul edildiğini say.
3. 20 depoda 5'ten az gerçek hata çıkarsa ürün fikri zayıftır, kural listesini değiştir.

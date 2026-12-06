# PACIK.LV privātuma politika — MELNRAKSTS

> **Publicēts 2026-12-06 kā `/privatums` (`address-api/privatums.html`) ar īpašnieka norādīto vārdu un e-pastu. Jurista pārbaude vēl nav veikta.** Iepriekšējā piezīme: Šo tekstu sagatavoja izstrādātājs, nevis jurists. Pirms publicēšanas to jāpārbauda
> juristam vai datu aizsardzības speciālistam atbilstoši VDAR (Regula (ES) 2016/679) un Fizisko personu
> datu apstrādes likumam. Laukumi `[…]` jāaizpilda īpašniekam. Atzīmes **[PĀRBAUDĪT]** norāda faktus,
> kas vēl jāapstiprina.

Spēkā no: `[datums]` · Versija: `[2027-01-01]` (tai jāsakrīt ar `CONSENT_VERSION` mājaslapas kodā)

## 1. Pārzinis

Personas datu apstrādes pārzinis ir `[vārds, uzvārds / uzņēmuma nosaukums]`, `[personas kods vai reģ. nr.]`,
`[adrese]`. Ar jautājumiem par datiem raksti uz `[e-pasts]` vai zvani `[tālrunis]`.

## 2. Kādus datus apstrādājam

| Dati | No kurienes |
|---|---|
| Vārds (nav obligāts), tālruņa numurs, e-pasts (nav obligāts) | Tu norādi formā |
| Īpašuma adrese, tips, platība, zemes platība un veids, stāvoklis | Tu norādi formā |
| Atbilde uz jautājumu par pārdošanas plāniem, konsultācijas pieprasījums | Tu norādi rezultāta lapā |
| Aprēķinātā tirgus vērtība un diapazons | Mūsu automātiskais aprēķins |
| Piekrišanas fakts, piekrišanas versija, laiks | Formas iesniegšana |
| IP adrese un tehniskie pieprasījumu žurnāli | Serveris, drošības un ļaunprātīgas izmantošanas novēršanai |

Mēs nevācam īpašas kategorijas datus. Analītikas vai reklāmas sīkdatnes mājaslapa šobrīd nelieto **[PĀRBAUDĪT pirms publicēšanas]**.

## 3. Kāpēc un uz kāda pamata

| Mērķis | Tiesiskais pamats |
|---|---|
| Sagatavot īpašuma vērtējumu un sazināties ar tevi par šo pieprasījumu | Tava piekrišana (VDAR 6. panta 1. punkta a) apakšpunkts) |
| Piedāvāt nekustamā īpašuma pārdošanas pakalpojumu, ja izrādi interesi | Tava piekrišana, pasākumi pirms līguma noslēgšanas (b) apakšpunkts) |
| Sūtīt jaunumus un piedāvājumus | Atsevišķa, brīvprātīga piekrišana mārketingam (a) apakšpunkts) |
| Drošība, krāpšanas un surogātpasta novēršana | Leģitīmās intereses (f) apakšpunkts) |

Piekrišanu vari atsaukt jebkurā brīdī, rakstot uz `[e-pasts]`. Atsaukšana neietekmē jau veiktās
apstrādes likumību.

## 4. Automatizētais vērtējums

Vērtējums tiek aprēķināts automātiski no VZD reģistrētajiem darījumiem. Tas ir informatīvs, nav
sertificēts vērtējums un nerada tev juridiskas sekas (VDAR 22. pants nav piemērojams). Ja vēlies, vērtējumu
pārbauda cilvēks: speciālists.

## 5. Kas saņem datus (apstrādātāji)

| Saņēmējs | Kāpēc | Atrašanās vieta |
|---|---|---|
| Google Cloud / Firebase (Google Ireland Ltd.) | Mājaslapas darbība, pieteikumu glabāšana | Serveri un pieteikumu datubāze ES (Beļģija, europe-west1) |
| Pipedrive OÜ | Klientu attiecību pārvaldība (CRM) | **[PĀRBAUDĪT konta datu reģionu Pipedrive iestatījumos]** |

Datus nepārdodam un nenododam trešajām personām reklāmai.

## 6. Cik ilgi glabājam

**[Īpašniekam jāizlemj. Ieteikums:]**
- Pieteikumi, kas nekļūst par klientu: **24 mēneši** pēc pēdējā kontakta, tad dzēšam.
- Klienti, ar kuriem noslēgts līgums: tik ilgi, cik prasa līgums un grāmatvedības un normatīvie akti.
- Piekrišanu ieraksti: kamēr glabājam attiecīgos datus, plus 3 gadi pierādījumiem.
- Servera žurnāli: līdz 30 dienām **[PĀRBAUDĪT Cloud Logging iestatījumus]**.

## 7. Tavas tiesības

Tev ir tiesības:
- piekļūt saviem datiem;
- labot tos;
- dzēst tos;
- ierobežot to apstrādi;
- iebilst pret apstrādi;
- saņemt datus pārnesamā formātā;
- atsaukt piekrišanu.

Raksti uz `[e-pasts]`; atbildēsim viena mēneša laikā.

Sūdzību vari iesniegt Datu valsts inspekcijai (www.dvi.gov.lv, Elijas iela 17, Rīga, LV-1050).

## 8. Datu avoti vērtējumam

Darījumu un adrešu dati: Valsts zemes dienests (VZD), atvērtie dati, licence CC BY 4.0.

## 9. Izmaiņas

Par būtiskām izmaiņām informēsim šajā lapā. Ja izmaiņas skar piekrišanas pamatu, lūgsim piekrišanu no jauna.

---

### Tehniskās piezīmes izstrādātājam (nepublicēt)

- Pēc apstiprināšanas:
  - publicēt kā `/privatums`;
  - pievienot saiti piekrišanas izvēles rūtiņas tekstā un kājenē;
  - mainīt `CONSENT_VERSION` mājaslapas kodā.
- Glabāšanas termiņiem vajadzīgs automātisks dzēšanas darbs (Firestore `submissions`, `leadEvents`,
  `crmSync`) un tā pati politika Pipedrive pusē.
- Datu subjekta pieprasījumiem vajadzīga procedūra: kā atrast un dzēst ierakstu Firestore un Pipedrive.

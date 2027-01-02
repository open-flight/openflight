---
icon: lucide/radio-tower
---

# Radio Rules: Check Your Region First

OpenFlight's radars are radio transmitters, and every country sets its own
rules for them: which frequencies, how much power, and sometimes which kind of
signal or an equipment approval.

!!! danger "You are responsible for your own build"

    OpenFlight is a device you build yourself. **Before you power it on, look
    up what the law in your region permits for both radars**, in the
    regulator's current text. Look it up again when you travel with the unit.

    The lists on this page are a **historical, incomplete reading** of some
    rules, made on 2027-01-02. They can be wrong or out of date, they are not
    legal advice, and a country being listed does not mean your build is
    permitted there. If you cannot confirm that a radar is permitted, do not
    transmit with it.

**Know your country's rules?** Post them in
[#543](https://github.com/open-flight/openflight/issues/543), for either
radar. Many countries below are unread or unclear.

## What Your Build Transmits

| Radar | Band | Signal | Power |
|---|---|---|---|
| OPS243-A (ball and club speed) | 24 GHz | A constant tone at 24.125 GHz | **Not settled: about 4 mW to 400 mW EIRP**, see below |
| TI IWR6843 (launch angle, optional) | 60 GHz | A sweep from 60.0 to 63.8 GHz | About 12 dBm into the antenna, about 17-18 dBm (50-60 mW) EIRP |

EIRP is the power radiated in the antenna's strongest direction. 20 dBm is
100 mW. The IWR6843 figures are estimates from datasheets. Nobody has measured
an OpenFlight build.

Two sources disagree about the OPS243-A. Its
[FCC exposure report](https://fccid.io/2ALLL243A/RF-Exposure-Info/RF-Exposure-Report-4525697)
of October 2019 gives 5.96 dBm (4 mW) EIRP with an 11 dBi antenna. It does not
name the power level used, and the figure is for 24,161 MHz, not the
24,125 MHz OpenFlight uses. The
[product brief](https://omnipresense.com/wp-content/uploads/2024/01/OPS243-Product-Brief_004-F.pdf)
gives 11 dBm into the antenna, which would be 22 dBm (160 mW) EIRP, or 26 dBm
(400 mW) with the 15 dBi gain in the
[2019 advance datasheet](../radar/OPS-DS-003-01_OPS243-Datasheet.pdf). So we
cannot say whether it is under a 100 mW limit.

**OpenFlight uses the same radio settings in every country.** It does not look
at where you are, and it does not stop you from transmitting where you may not.
Settings per country for the IWR6843 are being worked on in
[#524](https://github.com/open-flight/openflight/issues/524).

The deprecated K-LD7 is also a 24 GHz transmitter. Its rules were not looked up.

## How To Check Your Region

1. Find your radio regulator and its rules for licence-exempt **short-range
   devices**, **radiodetermination** or **field disturbance sensors**.
2. Look up **24.125 GHz** and **60.0-63.8 GHz**. For each, note the permitted
   band, the power limit, any limit on the kind of signal, and any condition
   such as "fixed installations only".
3. Check whether the equipment needs approval, and whether there is an
   exception for devices you build for yourself.
4. If the text is unclear, ask the regulator.

A module approval does not answer this for you. The OPS243-A has an FCC ID
(2ALLL243A) and an IC number (24107-243-A) for the United States and Canada.
Its [EU declaration](https://omnipresense.com/wp-content/uploads/2019/05/OmniPreSense_CE_Declaration_of_Conformity_Safety_220329.pdf)
of March 2022 lists safety and EMC standards, but not EN 300 440, the radio
standard European rules name for 24 GHz. The IWR6843LEVM is an evaluation
board running OpenFlight's own firmware.

## 24 GHz: What We Read For The OPS243

Read on 2027-01-02. Not exhaustive.

The EU-wide rule does not cover this signal:
[Decision 2025/105](https://eur-lex.europa.eu/eli/dec_impl/2025/105/oj) opens
24.15-24.25 GHz to general devices, and at 24.125 GHz it lists only vehicle and
level-probing radars. Each country's own text decides, and they differ.

| Where | What the text says | Source |
|---|---|---|
| United States | 24.075-24.175 GHz, field disturbance sensors: 2500 mV/m at 3 m (about 33 dBm EIRP) | [47 CFR 15.245](https://www.law.cornell.edu/cfr/text/47/15.245) |
| Canada | The same limit. The standard requires certified equipment | [RSS-210 issue 11](https://ised-isde.canada.ca/site/spectrum-management-telecommunications/en/devices-and-equipment/radio-equipment-standards/radio-standards-specifications-rss/rss-210-licence-exempt-radio-apparatus-category-i-equipment), Annex F.1 |
| Brazil, Taiwan | The same limit, for field disturbance sensors. Brazil requires approved equipment; Taiwan may | [Ato 14448](https://informacoes.anatel.gov.br/legislacao/atos-de-certificacao-de-produtos/2017/1139-ato-14448) item 9.1, [LP0002](https://www.rootlaw.com.tw/Attach/L-Doc/A040410001019700-1130206-1000-001.pdf) section 4.11.1 |
| Austria, Belgium, Bulgaria, Croatia, Czechia, Denmark, Estonia, Finland, Germany, Hungary, Ireland, Italy, Latvia, Malta, Netherlands, Poland, Romania, Spain, Sweden | **100 mW EIRP** at 24.125 GHz in the national text. Some of these texts are older editions: Netherlands 2015, Croatia 2008, Finland 2025 | [AT](https://www.fb.gv.at/dam/jcr:4a2e158d-0b0b-4518-81ce-ec3249ecd328/FSB-LD%20-%20Short%20Range%20Devices%20Stand%2016%20April%202026.pdf), [BE](https://www.bipt.be/index.php/file/cc73d96153bbd5448a56f19d925d05b1379c7f21/17347b63ebab777fcc840af071265a671976f1fc/raadpleging-radio-interfaces.pdf), [BG](https://crc.bg/files/Prilojenie%202.1.%20non-specific%20short%20range%20devices.pdf), [HR](https://www.hakom.hr/userDocsImages/dokumenti/Opca_dozvola_99.pdf), [CZ](https://portal.gov.cz/vestniky/a9qaats/1531028547.pdf), [DK](https://www.retsinformation.dk/eli/lta/2025/941/pdf), [EE](https://www.riigiteataja.ee/aktilisa/1170/5202/4017/MKM_m15_Lisa4.pdf), [FI](https://www.traficom.fi/files/media/regulation/Regulation%2015AV2025M.pdf), [DE](https://www.bundesnetzagentur.de/DE/Fachthemen/Telekommunikation/Frequenzen/Allgemeinzuteilungen/_DL/vfg91_2025.pdf?__blob=publicationFile&v=3), [HU](https://stir.nmhh.hu/publicview/open.php?f=rendelet3_hu.html), [IE](https://comreg.ie/media/2024/05/02_71-R16.pdf), [IT](https://www.mimit.gov.it/images/stories/digitale/05-Note.pdf), [LV](https://www.vestnesis.lv/op/2026/185.5), [MT](https://www.mca.org.mt/sites/default/files/pageattachments/Schedule%2004%20-%20Non-specific%20SRDs_R1.pdf), [NL](https://zoek.officielebekendmakingen.nl/stcrt-2015-3750.pdf), [PL](https://eli.gov.pl/api/acts/DU/2026/1500/text/O/D20261500.pdf), [RO](https://www.ancom.ro/wp-content/uploads/2025/11/RO_IR_SRD_05_Dispozitive_destinate_aplicatiilor_de_radiodeterminare_v5_en.pdf), [ES](https://www.boe.es/buscar/act.php?id=BOE-A-2021-21346), [SE](https://pts.se/contentassets/b05c8a7d01a64783aafc6a19e1b78590/ptsfs-2025-1-foreskrifter-om-undantag-fran-tillstandsplikt-for-anvandning-av-vissa-radiosandare.pdf) |
| Switzerland, Liechtenstein, Norway, Serbia, Bosnia and Herzegovina, Moldova, Türkiye, North Macedonia (2014 text) | **100 mW EIRP** | [CH, LI](https://www.ofcomnet.ch/api/RIR/1008/13), [NO](https://lovdata.no/dokument/SF/forskrift/2012-01-19-77), [RS](https://www.ratel.rs/storage/upload/2024/11/Pravilnik-o-uslovima-dodele-i-koriscenja-radiofrekvencijskog-spektra-po-rezimu-ospteg-ovlascenja-.pdf), [BA](https://sluzbenilist.ba/page/akt/tAb1DAP1Jg8=), [MD](https://www.arcom.md/files/doc/snmfr/TNABF_RO_2025.pdf), [TR](https://www.btk.gov.tr/s3/web-btk-site/7708c26c-5161-4919-8b3d-daa31d4ac8fb/2026/07/b02b513d-09b2-4035-bc04-64f59d02f707.pdf), [MK](https://aek.mk/wp-content/uploads/2014/09/k2_attachments_20140918_RULEBOOK_ON_RADIO_FREQUENCIES_ALLOWED_FOR_USE_WITHOUT_RADIO_FREQUENCY_USE_LICENCE.pdf) |
| South Africa, United Arab Emirates | **100 mW EIRP**. South Africa requires type approval | [Annexure B](https://www.icasa.org.za/uploads/files/Notice-to-amend-Annexure-B-of-the-Radio-Frequency-Spectrum.pdf), [UAE](https://tdra.gov.ae/-/media/About/regulations-and-ruling/EN/UWB-and-SRD-Regulations-50.ashx) |
| **France** | **0.1 mW EIRP in 24.10-24.15 GHz**, where the OPS243 transmits. 100 mW is for "fixed applications" only, and the text does not define them | [ARCEP decision 2021-1589](https://www.arcep.fr/uploads/tx_gsavis/21-1589.pdf), pages 26-27 |
| **Slovakia** | **1 mW EIRP** at 24.125 GHz. The 100 mW row for general devices starts at 24.15 GHz | [Permit VPR-06/2023](https://www.teleoff.gov.sk/files/urad/vyrocne-spravy-vestniky/vestniky/vestnik-rocnik-2023/52884_vestnik-c1_2023_final_a.pdf), row 12 |
| **United Kingdom** | In 24.05-24.15 GHz a radar must sweep at 2 MHz per ms or faster. **The OPS243's constant tone does not sweep** | [Ofcom IR 2030](https://www.ofcom.org.uk/siteassets/resources/documents/spectrum/interface-requirements/ir-2030.pdf), entry IR2030/12/9 |
| Albania, Iceland | Unclear. Albania's row for general devices starts at 24.15 GHz. Iceland's table gives the band but no limit | [Albania](https://akep.al/wp-content/uploads/2023/09/PPF-i-ndryshuar.pdf), [Iceland](https://island.is/s/fjarskiptastofa/tidniheimildir) |
| **Ukraine** | The 2024 list has only vehicle and level-probing radars at 24.125 GHz. A 2026 amendment was not read | [Resolution 361](https://nkek.gov.ua/static-objects/nkek/imported_content/66df13f5e5601.pdf) |
| Andorra, Cyprus, Georgia, Greece, Lithuania, Luxembourg, Montenegro, Portugal, San Marino, Slovenia, Vatican City | CEPT lists 100 mW EIRP as implemented. **The national limit was not read or not found.** Slovakia has the same listing and allows 1 mW | [ERC Recommendation 70-03](https://docdb.cept.org/document/845), band m |
| Monaco, Azerbaijan | Monaco: no information. Azerbaijan: not implemented | [ERC Recommendation 70-03](https://docdb.cept.org/document/845), band m |
| **Mexico** | 24 GHz is not on the list of licence-free bands | [IFT list, May 2025](https://www.ift.org.mx/sites/default/files/contenidogeneral/espectro-radioelectrico/inventariodebandasdefrecuenciasclasificadascomoespectrolibre-mayo2025.pdf) |
| Japan | Antenna gain and power together up to about 37 dBm EIRP, only with Japan's conformity mark. Whether a constant tone is allowed was not read | [Radio Equipment Regulations](https://laws.e-gov.go.jp/law/325M50080000018), article 49-14 |
| South Korea | 100 mW EIRP and at most 10 mW into the antenna, with a conformity assessment | [Notice 2026-70](https://www.law.go.kr/행정규칙/신고하지아니하고개설할수있는무선국용무선설비의기술기준), article 12 |
| China | 20 mW EIRP | [MIIT Announcement 52 of 2019](https://www.gov.cn/xinwen/2019-11/28/5456765/files/3affdd25607d49148a92f3ecf1dddc13.pdf), class H |
| India, Malaysia | **Not read.** The regulators' sites refused automated access | |
| Australia | 24.00-24.25 GHz, radar sensors: 1 W EIRP | [LIPD Class Licence 2025](https://www.legislation.gov.au/F2025L01047/asmade/2025-09-05/text/original/pdf), table 9 item 1 |
| **Singapore** | 24.00-24.25 GHz: 100 mW EIRP, but "**Radar gun devices are not allowed** to operate under this provision". The text does not say whether a golf speed radar counts as one; ask the regulator | [IMDA TS SRD](https://www.imda.gov.sg/-/media/imda/files/regulation-licensing-and-consultations/ict-standards/telecommunication-standards/radio-comms/imdatssrd.pdf), table 1 row 38c |
| New Zealand | 24.00-24.25 GHz: 1 W EIRP | [Short Range Devices Notice 2022](https://gazette.govt.nz/notice/id/2022-go3100) |
| Everywhere else | **Not looked up** | |

## 60 GHz: What We Read For The IWR6843

Read on 2027-01-02. Not exhaustive.

| Where | What the text says | Source |
|---|---|---|
| EU countries (Croatia is listed as limited, no reason given) | 57-64 GHz: 100 mW EIRP **and 10 dBm transmit power**. The estimate above is about 2 dB over the second limit | [EU Implementing Decision 2025/105](https://eur-lex.europa.eu/eli/dec_impl/2025/105/oj), band 74a |
| Switzerland, Liechtenstein | Same | [OFCOM RIR1008-31](https://www.ofcomnet.ch/api/rir/1008/31) |
| Norway, Türkiye | Same | [Norway](https://lovdata.no/dokument/SF/forskrift/2012-01-19-77) § 8 (27), [Türkiye](https://www.btk.gov.tr/s3/web-btk-site/7708c26c-5161-4919-8b3d-daa31d4ac8fb/2026/07/b02b513d-09b2-4035-bc04-64f59d02f707.pdf) table 1 row 28 |
| Serbia, Albania, Iceland, Moldova | Same limits, in the national rule or by reference to the European one | [Serbia](https://www.ratel.rs/storage/upload/2024/11/Pravilnik-o-uslovima-dodele-i-koriscenja-radiofrekvencijskog-spektra-po-rezimu-ospteg-ovlascenja-.pdf), [Albania](https://akep.al/wp-content/uploads/2023/09/PPF-i-ndryshuar.pdf), [Iceland](https://island.is/s/fjarskiptastofa/tidniheimildir), [Moldova](https://www.arcom.md/files/doc/snmfr/TNABF_RO_2025.pdf) |
| United Kingdom, Estonia, Bosnia and Herzegovina, Australia | Same, and at most 13 dBm per MHz | [Estonia](https://www.riigiteataja.ee/aktilisa/1170/5202/4017/MKM_m15_Lisa4.pdf) sheet 4.32, [UK](https://www.ofcom.org.uk/siteassets/resources/documents/spectrum/interface-requirements/ir-2030.pdf), [Bosnia and Herzegovina](https://sluzbenilist.ba/page/akt/tAb1DAP1Jg8=), [Australia](https://www.legislation.gov.au/F2025L01047/asmade/2025-09-05/text/original/pdf) |
| South Africa | 57-64 GHz: 100 mW EIRP. Radio equipment must be type-approved | [Annexure B](https://www.icasa.org.za/uploads/files/Notice-to-amend-Annexure-B-of-the-Radio-Frequency-Spectrum.pdf) |
| United Arab Emirates, Singapore | 57-64 GHz: 100 mW EIRP | [UAE](https://tdra.gov.ae/-/media/About/regulations-and-ruling/EN/UWB-and-SRD-Regulations-50.ashx), [Singapore](https://www.imda.gov.sg/-/media/imda/files/regulation-licensing-and-consultations/ict-standards/telecommunication-standards/radio-comms/imdatssrd.pdf) |
| New Zealand | 57-71 GHz: 20 W EIRP | [Short Range Devices Notice 2022](https://gazette.govt.nz/notice/id/2022-go3100) |
| **United States, Canada, Brazil, Mexico** | A radar that sweeps without pauses: **-10 dBm transmit power and 10 dBm EIRP**. The estimate above is over both. Canada, Brazil and Mexico also require approved equipment | [47 CFR 15.255](https://www.ecfr.gov/current/title-47/chapter-I/subchapter-A/part-15/subpart-C/subject-group-ECFR2f2e5828339709e/section-15.255)(c)(2), [RSS-210](https://ised-isde.canada.ca/site/spectrum-management-telecommunications/en/devices-and-equipment/radio-equipment-standards/radio-standards-specifications-rss/rss-210-licence-exempt-radio-apparatus-category-i-equipment) Annex J, [Ato 14158](https://informacoes.anatel.gov.br/legislacao/atos-de-certificacao-de-produtos/2025/2070-ato-14158), [Acuerdo P/IFT/210824/297](https://dof.gob.mx/nota_detalle.php?codigo=5738654&fecha=10/09/2024) |
| **Japan** | 13 dBm EIRP with a transmission-time limiter. This board's settings do not fit | [Radio Equipment Regulations](https://laws.e-gov.go.jp/law/325M50080000018), article 49-14 |
| **Taiwan** | Excludes field disturbance sensors that are not fixed | [LP0002](https://www.rootlaw.com.tw/Attach/L-Doc/A040410001019700-1130206-1000-001.pdf), section 4.13 |
| **China** | The radar rules list no band between 57 and 71 GHz | MIIT 2025 No. 22 |
| **South Korea** | Every device must send its own identification code, which this radar does not | [Notice 2026-70](https://www.law.go.kr/행정규칙/신고하지아니하고개설할수있는무선국용무선설비의기술기준), article 10(4) |
| **Georgia, Ukraine, Azerbaijan** | Listed as not having implemented the European rule. A Ukrainian list of 2024 does open the band, and its 2026 amendment was not read | [ERC Recommendation 70-03](https://docdb.cept.org/document/845), [Resolution 361](https://nkek.gov.ua/static-objects/nkek/imported_content/66df13f5e5601.pdf) entry 145 |
| India, Malaysia, Andorra, Monaco, Montenegro, North Macedonia, San Marino, Vatican City | The national rule was not read, or not in full | |
| Everywhere else | **Not looked up** | |

## Home-Built Devices

Some countries have a provision for devices you build for yourself. In the
United States, [47 CFR 15.23](https://www.law.cornell.edu/cfr/text/47/15.23)
waives the equipment authorization for up to five devices for personal use that
are not marketed and not built from a kit. The builder is still expected to
meet the technical limits as far as practicable. Check whether your country has
anything similar, and do not assume it does.

Selling a kit or a finished unit is a different matter and needs its own
approval.

## Report What You Find

Post your country's rules, a correction or a measurement in
[#543](https://github.com/open-flight/openflight/issues/543), with a link to
the regulator's text. The issue has a form to copy and lists the countries where
help is needed most.

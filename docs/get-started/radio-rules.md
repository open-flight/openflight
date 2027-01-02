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

## What Your Build Transmits

| Radar | Band | Signal | Power |
|---|---|---|---|
| OPS243-A (ball and club speed) | 24 GHz | A constant tone at 24.125 GHz | 11 dBm into the antenna ([product brief](https://omnipresense.com/wp-content/uploads/2024/01/OPS243-Product-Brief_004-F.pdf)). With the 15 dBi antenna gain in the [2019 advance datasheet](../radar/OPS-DS-003-01_OPS243-Datasheet.pdf), about 26 dBm (400 mW) EIRP |
| TI IWR6843 (launch angle, optional) | 60 GHz | A sweep from 60.0 to 63.8 GHz | About 12 dBm into the antenna, about 17-18 dBm (50-60 mW) EIRP |

EIRP is the power radiated in the antenna's strongest direction. 20 dBm is
100 mW. These are estimates from datasheets. Nobody has measured an OpenFlight
build.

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

| Where | What the text says | Source |
|---|---|---|
| United States | 24.075-24.175 GHz, field disturbance sensors: 2500 mV/m at 3 m (about 33 dBm EIRP) | [47 CFR 15.245](https://www.law.cornell.edu/cfr/text/47/15.245) |
| Canada | The same limit. The standard requires certified equipment | [RSS-210 issue 11](https://ised-isde.canada.ca/site/spectrum-management-telecommunications/en/devices-and-equipment/radio-equipment-standards/radio-standards-specifications-rss/rss-210-licence-exempt-radio-apparatus-category-i-equipment), Annex F.1 |
| Most of Europe (CEPT) | 24.00-24.25 GHz: **100 mW (20 dBm) EIRP**. The estimate above is over this limit | [ERC Recommendation 70-03](https://docdb.cept.org/document/845), October 2026, annex 1 band m and annex 6 band m. National texts not read |
| **France** | **0.1 mW EIRP in 24.10-24.15 GHz**, where the OPS243 transmits, unless it is a fixed installation | Same, national remarks |
| **United Kingdom** | In 24.05-24.15 GHz a radar must sweep at 2 MHz per ms or faster. **The OPS243's constant tone does not sweep** | [Ofcom IR 2030](https://www.ofcom.org.uk/siteassets/resources/documents/spectrum/interface-requirements/ir-2030.pdf), entry IR2030/12/9 |
| Latvia, Monaco, Azerbaijan | Latvia: limited, no reason given. Monaco: no information. Azerbaijan: not implemented | ERC Recommendation 70-03 |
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
| Norway | Same | [Fribruksforskriften](https://lovdata.no/dokument/SF/forskrift/2012-01-19-77) § 8 (27) |
| Serbia, Albania, Iceland, Moldova | Same limits, in the national rule or by reference to the European one | [Serbia](https://www.ratel.rs/storage/upload/2024/11/Pravilnik-o-uslovima-dodele-i-koriscenja-radiofrekvencijskog-spektra-po-rezimu-ospteg-ovlascenja-.pdf), [Albania](https://akep.al/wp-content/uploads/2023/09/PPF-i-ndryshuar.pdf), [Iceland](https://island.is/s/fjarskiptastofa/tidniheimildir), [Moldova](https://www.arcom.md/files/doc/snmfr/TNABF_RO_2025.pdf) |
| United Kingdom, Bosnia and Herzegovina, Australia | Same, and at most 13 dBm per MHz | [UK](https://www.ofcom.org.uk/siteassets/resources/documents/spectrum/interface-requirements/ir-2030.pdf), [Bosnia and Herzegovina](https://sluzbenilist.ba/page/akt/tAb1DAP1Jg8=), [Australia](https://www.legislation.gov.au/F2025L01047/asmade/2025-09-05/text/original/pdf) |
| South Africa | 57-64 GHz: 100 mW EIRP. Radio equipment must be type-approved | [Annexure B](https://www.icasa.org.za/uploads/files/Notice-to-amend-Annexure-B-of-the-Radio-Frequency-Spectrum.pdf) |
| United Arab Emirates, Singapore | 57-64 GHz: 100 mW EIRP | [UAE](https://tdra.gov.ae/-/media/About/regulations-and-ruling/EN/UWB-and-SRD-Regulations-50.ashx), [Singapore](https://www.imda.gov.sg/-/media/imda/files/regulation-licensing-and-consultations/ict-standards/telecommunication-standards/radio-comms/imdatssrd.pdf) |
| New Zealand | 57-71 GHz: 20 W EIRP | [Short Range Devices Notice 2022](https://gazette.govt.nz/notice/id/2022-go3100) |
| **United States, Canada, Brazil, Mexico** | A radar that sweeps without pauses: **-10 dBm transmit power and 10 dBm EIRP**. The estimate above is over both. Canada, Brazil and Mexico also require approved equipment | [47 CFR 15.255](https://www.ecfr.gov/current/title-47/chapter-I/subchapter-A/part-15/subpart-C/subject-group-ECFR2f2e5828339709e/section-15.255)(c)(2), [RSS-210](https://ised-isde.canada.ca/site/spectrum-management-telecommunications/en/devices-and-equipment/radio-equipment-standards/radio-standards-specifications-rss/rss-210-licence-exempt-radio-apparatus-category-i-equipment) Annex J, [Ato 14158](https://informacoes.anatel.gov.br/legislacao/atos-de-certificacao-de-produtos/2025/2070-ato-14158), [Acuerdo P/IFT/210824/297](https://dof.gob.mx/nota_detalle.php?codigo=5738654&fecha=10/09/2024) |
| **Japan** | 13 dBm EIRP with a transmission-time limiter. This board's settings do not fit | [Radio Equipment Regulations](https://laws.e-gov.go.jp/law/325M50080000018), article 49-14 |
| **Taiwan** | Excludes field disturbance sensors that are not fixed | [LP0002](https://www.rootlaw.com.tw/Attach/L-Doc/A040410001019700-1130206-1000-001.pdf), section 4.13 |
| **China** | The radar rules list no band between 57 and 71 GHz | MIIT 2025 No. 22 |
| **Georgia, Ukraine, Azerbaijan** | Listed as not having implemented the European rule | [ERC Recommendation 70-03](https://docdb.cept.org/document/845) |
| India, South Korea, Malaysia, Türkiye, Andorra, Monaco, Montenegro, North Macedonia, San Marino, Vatican City | The national rule was not read, or not in full | |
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

## Found A Mistake?

Open an [issue](https://github.com/open-flight/openflight/issues) with a link to
the regulator's text.

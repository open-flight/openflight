# Radio Rules By Country

The IWR6843 is a 60 GHz radio transmitter, and each country sets its own limits
for that band. This page lists the countries we have looked at, what the radar
can be set up for in each, and what is planned for the rest.

!!! warning "Planned for firmware 1.2.0"
    The country setting described here is written and in review, and **not
    released yet**. Firmware 1.1.0 has one setting everywhere: a 60.0-63.8 GHz
    sweep at full power, and the kiosk does not look at the country. See
    [The plan](#the-plan).

Rules checked: 2027-01-02. Settings are configured from the rule texts. Nobody
has measured a board. The sources are re-read every two months; see the
[re-check hand-off](../development/radio-rules-recheck.md).

## What The Kiosk Will Do

1. The country is the Raspberry Pi's Wi-Fi country, read at every start.
   OpenFlight keeps no country of its own and never looks up your location.
   Set it in Raspberry Pi Imager when you flash the card, or later:
   `sudo raspi-config nonint do_wifi_country SE` (or `raspi-config` >
   Localisation Options > WLAN Country). Set it also when the Pi is on
   Ethernet.
2. If you take the unit to another country, change the Pi's Wi-Fi country and
   restart. That also keeps the Pi's own Wi-Fi within that country's rules.
3. At every start the kiosk looks the country up in
   `config/radio_regions.toml`, so a corrected rule takes effect with a
   normal software update. No firmware flash is needed.
4. The kiosk sends the radio settings to the board. From firmware 1.2.0 the
   board checks them and refuses to start if they are outside the limits of
   the settings profile.
5. `--iwr6843-country SE` names the country for one start in place of the
   Wi-Fi country. There is no default country and no switch that skips the
   lookup. With no country set the IWR6843 stays off, the OPS243 keeps
   working, and the kiosk says how to set one.

| Status | Meaning | What happens |
|---|---|---|
| `ok` | We read the rule in the regulator's own text, and a settings profile fits it | The radar runs |
| `unverified` | The country is listed as using a shared rule, but we have not read its national text | The radar runs, with a notice |
| `pending` | We read the rule. The profile it needs is not built yet | A notice in 1.2.0; see [The plan](#the-plan) |
| `blocked` | No profile fits, the band is not open, or we could not read the rule | The IWR6843 stays off. The OPS243 keeps working |

A country that is not in the list is treated as `blocked`.

## Countries

EIRP is the power radiated in the antenna's strongest direction. 100 mW is
20 dBm; 10 mW is 10 dBm.

### The radar runs (`ok`)

| Countries | Rule | Source |
|---|---|---|
| Austria, Belgium, Bulgaria, Cyprus, Czechia, Denmark, Finland, France, Germany, Greece, Hungary, Ireland, Italy, Latvia, Lithuania, Luxembourg, Malta, Netherlands, Poland, Portugal, Romania, Slovakia, Slovenia, Spain, Sweden | 57-64 GHz: 100 mW EIRP and 10 dBm transmit power | [EU Implementing Decision 2025/105](https://eur-lex.europa.eu/eli/dec_impl/2025/105/oj), band 74a |
| Türkiye | Same. The text ties the use to standard TS EN 305 550 | [BTK technical criteria](https://www.btk.gov.tr/s3/web-btk-site/7708c26c-5161-4919-8b3d-daa31d4ac8fb/2026/07/b02b513d-09b2-4035-bc04-64f59d02f707.pdf), table 1 row 28 |
| Switzerland, Liechtenstein | Same | [OFCOM RIR1008-31](https://www.ofcomnet.ch/api/rir/1008/31), edition 3.0 |
| Norway | Same. The text ties the use to standard EN 305 550 | [Fribruksforskriften](https://lovdata.no/dokument/SF/forskrift/2012-01-19-77) § 8 (27) |
| Serbia | Same | [RATEL rulebook of 29.10.2024](https://www.ratel.rs/storage/upload/2024/11/Pravilnik-o-uslovima-dodele-i-koriscenja-radiofrekvencijskog-spektra-po-rezimu-ospteg-ovlascenja-.pdf), annex 1 table 1.1 row n1. The 2025 amendments were not read |
| Albania | Same | [AKEP frequency use plan](https://akep.al/wp-content/uploads/2023/09/PPF-i-ndryshuar.pdf), section 7.7, band 74a |
| Iceland | The national table gives 57-64 GHz to non-specific short-range devices under the EU decision and its amendments | [Fjarskiptastofa frequency table](https://island.is/s/fjarskiptastofa/tidniheimildir), file of 2026-10-02 |
| Moldova | The national table allows short-range devices with the limits of ERC 70-03 (100 mW EIRP, 10 mW output power), as a secondary use | [National frequency table 2025](https://www.arcom.md/files/doc/snmfr/TNABF_RO_2025.pdf), note RN035 |
| United Kingdom | Same, plus 13 dBm per MHz | [Ofcom IR 2030](https://www.ofcom.org.uk/siteassets/resources/documents/spectrum/interface-requirements/ir-2030.pdf), published 23 October 2026, entry IR2030/1/45 |
| Estonia | Same, plus 13 dBm per MHz | [Regulation 96](https://www.riigiteataja.ee/aktilisa/1170/5202/4017/MKM_m15_Lisa4.pdf), annex 4, sheet 4.32 |
| Bosnia and Herzegovina | Same, plus 13 dBm per MHz | [Rule 81/2017](https://sluzbenilist.ba/page/akt/tAb1DAP1Jg8=), Official Gazette 4/18, annex II row 33 |
| Australia | Same, plus 13 dBm per MHz | [LIPD Class Licence 2025](https://www.legislation.gov.au/F2025L01047/asmade/2025-09-05/text/original/pdf), item 23 and clause 3 |
| South Africa | 57-64 GHz: 100 mW EIRP. The same text says all radio apparatus must be type-approved by ICASA | [Annexure B](https://www.icasa.org.za/uploads/files/Notice-to-amend-Annexure-B-of-the-Radio-Frequency-Spectrum.pdf), Gazette 48643 (2023) |
| New Zealand | 57-71 GHz: 13 dBW (20 W) EIRP with no special condition | [General User Radio Licence for Short Range Devices, Notice 2022](https://gazette.govt.nz/notice/id/2022-go3100), in force 2022-08-01 |
| United Arab Emirates | 57-64 GHz: 100 mW EIRP | [UWB and SRD Regulations 5.0](https://tdra.gov.ae/-/media/About/regulations-and-ruling/EN/UWB-and-SRD-Regulations-50.ashx) (2023) |
| Singapore | 57-64 GHz: 100 mW EIRP | [IMDA TS SRD](https://www.imda.gov.sg/-/media/imda/files/regulation-licensing-and-consultations/ict-standards/telecommunication-standards/radio-comms/imdatssrd.pdf), issue 1 revision 3, Table 1 row 39b |

### The radar runs, with a notice (`unverified`)

| Countries | Why | Source |
|---|---|---|
| Andorra, Monaco, Montenegro, North Macedonia, San Marino, Vatican City | Listed as having implemented the European rule (100 mW EIRP, 10 mW output power). National text not read, or not found: North Macedonia's 2014 rulebook has no such row and a draft of March 2026 has it; San Marino's Decree 68/2023 does not mention the band | [CEPT ERC Recommendation 70-03](https://docdb.cept.org/document/845), edition of October 2026, band n1 |
| Croatia | Listed as "limited implementation", with no explanation. Croatia's own table gives the band to non-specific devices under a general licence; the licence with the limits was not found. Croatia is also bound by the EU decision | Same |
| Malaysia | Indexed as 57-64 GHz, 10 W EIRP, for communication devices. The regulator's site could not be opened, and whether a radar counts is not settled | [Class Assignment No. 2 of 2025](https://www.mcmc.gov.my/skmmgovmy/media/General/pdf2/Class-Assignment-No-2-of-2025.pdf) |

### Waiting for the paused profile (`pending`)

The United States, Canada, Brazil and Mexico share one rule. A radar that
sweeps without pauses is limited to -10 dBm conducted power and 10 dBm EIRP.
It may use 20 dBm EIRP between 57.0 and 61.56 GHz if the transmitter is off for
16.5 ms in every 33 ms, counting only gaps of 2 ms or more.

| Country | Source | Note |
|---|---|---|
| United States | [47 CFR 15.255](https://www.ecfr.gov/current/title-47/chapter-I/subchapter-A/part-15/subpart-C/subject-group-ECFR2f2e5828339709e/section-15.255)(c)(2)(ii) | |
| Canada | [RSS-210 issue 11](https://ised-isde.canada.ca/site/spectrum-management-telecommunications/en/devices-and-equipment/radio-equipment-standards/radio-standards-specifications-rss/rss-210-licence-exempt-radio-apparatus-category-i-equipment), Annex J.3.2(b)(ii) | The standard requires certification of equipment |
| Brazil | Ato 14448, item 17.2.2.2, as replaced by [Ato 14158](https://informacoes.anatel.gov.br/legislacao/atos-de-certificacao-de-produtos/2025/2070-ato-14158) (2025) | The upper limit is written as below 20 dBm. Mandatory since 2026-04-06 |
| Mexico | [Acuerdo P/IFT/210824/297](https://dof.gob.mx/nota_detalle.php?codigo=5738654&fecha=10/09/2024), DOF 2024-09-10, Tabla 1 | Names FMCW radar as a field disturbance sensor. Equipment must be homologated. The telecom law of July 2025, which replaced the IFT, keeps its acts in force |

### The radar stays off (`blocked`)

| Country | Why | Source |
|---|---|---|
| Japan | FMCW sensors at 57-64 GHz: 10 mW and 13 dBm EIRP, with a transmission-time limiter. No setting of this board fits | [Radio Equipment Regulations](https://laws.e-gov.go.jp/law/325M50080000018), article 49-14, item 12 |
| Taiwan | The 57-66 GHz rule excludes field disturbance sensors that are not fixed | [LP0002](https://www.rootlaw.com.tw/Attach/L-Doc/A040410001019700-1130206-1000-001.pdf), section 4.13 |
| China | The radar rules in force since 2026-01-01 list no radar band between 57 and 71 GHz | Radar radio management provisions, MIIT 2025 No. 22 |
| India | Only 61-61.5 GHz appears as licence-exempt. Official text not read | Secondary summaries of G.S.R. 1047(E) of 2018 |
| South Korea | Every device at 57-66 GHz must send its own identification code, and this radar does not | [MSIT notice 2026-70](https://www.law.go.kr/행정규칙/신고하지아니하고개설할수있는무선국용무선설비의기술기준), article 10(4) |
| Ukraine | The sources disagree. A national list of 2024 opens 57-64 GHz, and CEPT lists it as not implemented. An amendment of July 2026 was not read | [NKEK resolution 361](https://nkek.gov.ua/static-objects/nkek/imported_content/66df13f5e5601.pdf), entry 145 |
| Georgia, Azerbaijan | Listed as not having implemented the European rule | [CEPT ERC Recommendation 70-03](https://docdb.cept.org/document/845), edition of October 2026 |

Is your country missing or wrong? Post it in
[#543](https://github.com/open-flight/openflight/issues/543) with a link to the
regulator's text. That issue collects findings for both radars.

## What The Radar Transmits

These figures are estimates from the chip and board datasheets, not
measurements.

| | Today (firmware 1.1.0) | `wide` (1.2.0, planned) | `paused` (after 1.2.0, planned) |
|---|---|---|---|
| Sweep | 60.0-63.8 GHz | 60.0-63.8 GHz | 60.0-61.5 GHz |
| Transmit power back-off | 0 dB | 3 dB | 3 dB |
| Chip transmit power, typical | about 12 dBm | about 9 dBm | about 9 dBm |
| Radiated power (EIRP) | about 17-18 dBm | about 14-15 dBm | about 14-15 dBm |
| Bursts | 1.62 ms every 2 or 3 ms | 1.62 ms every 2 or 3 ms | 1.62 ms every 4 ms |
| Transmitter off per 33 ms, in gaps of 2 ms or more | none | none | 16.66 ms |
| Range step | 4.7 cm | 4.7 cm | 11.9 cm |
| Set up for | no country | the `ok` and `unverified` countries | United States, Canada, Brazil, Mexico |

- **Why the power goes down in 1.2.0.** Most countries in the list cap the
  transmit power at 10 dBm. The chip's typical full power is about 12 dBm, so
  today's setting is about 2 dB over that cap by the datasheet figure. A 3 dB
  back-off gives about 9 dBm. That leaves about 1 dB, and 12 dBm is a typical
  figure, not a maximum.
- **Why the Americas need pauses.** With a burst every 4 ms there are seven
  gaps of 2.38 ms in any 33 ms, which is 16.66 ms against the 16.5 ms the rule
  asks for. The price is a coarser range step and half as many bursts per
  second.
- **A third option in the same rule.** Between 57.0 and 59.4 GHz the four
  Americas countries allow 20 dBm EIRP indoors and 30 dBm outdoors with no
  pauses, and that range lies inside Europe's 57-64 GHz. The IWR6843 cannot
  tune below 60 GHz, so this needs a different radar board.
- **The density limit in Australia, the United Kingdom, Estonia and Bosnia
  and Herzegovina.** A sweep of about 14.5 dBm spread over 3.8 GHz
  averages about -21 dBm per MHz, against a limit of 13 dBm per MHz. How a lab
  would measure it decides.

## The Plan

| When | What | State |
|---|---|---|
| Today | One setting everywhere, at full power. By the datasheet estimate it is over the 10 dBm transmit-power cap and over the no-pause limit in the Americas | Firmware 1.1.0 |
| Firmware 1.2.0 | Country setting, the `wide` profile with 3 dB back-off, and a limit check on the board. `blocked` countries start without the IWR6843 | In review ([#523](https://github.com/open-flight/openflight/pull/523), [#530](https://github.com/open-flight/openflight/pull/530)); not run on a board |
| Right after 1.2.0 | Measure what the lower power costs: club and ball signal, missed shots, empty-bay fires. Redo the [azimuth check](azimuth-check.md). The result decides between 3 dB and 6 dB | Needs a board test |
| After 1.2.0 | The `paused` profile for the United States, Canada, Brazil and Mexico: first real units in firmware and host, then replay on the shared captures, then a board test beside a launch monitor | Real units in review ([#532](https://github.com/open-flight/openflight/pull/532)); the profile is not usable yet |
| Idea | A radar board for 57.0-59.4 GHz: one setting for Europe and the Americas, with no pauses. A hardware project | Not started |
| No plan yet | Japan, Taiwan, China, India, South Korea, Georgia, Ukraine, Azerbaijan | Radar stays off |

In firmware 1.2.0, before the `paused` profile exists, a `pending` country gets
a notice and the radar runs with the `wide` profile. By our estimate that is
above the power those countries allow for a radar that sweeps without pauses.

## What This Setting Is, And Is Not

- The setting configures the transmitter for the limits in the rule text. It
  is **not** a CE, RED, FCC, ISED or Anatel assessment, and nobody has measured
  a board. Transmit power, radiated power and off time can only be confirmed
  in a test lab.
- Treating this radar as a non-specific short-range device (Europe and the
  other 100 mW countries) or as a field disturbance sensor (Americas) is our
  reading of the texts. No regulator has ruled on it.
- Several texts require equipment approval in their own words: South Africa
  (type approval), Canada (certification), Brazil and Mexico (homologation).
  The US rules have a provision for home-built devices that are not marketed,
  not built from a kit and made in quantities of five or fewer (47 CFR 15.23);
  the builder is still expected to meet the technical limits.
- You build and run the radar, so using it within your country's rules is your
  responsibility. This page is a guide to the settings, not legal advice.
- Selling a kit or a finished product needs its own conformity assessment. A
  unit sold in the United States probably needs the country locked at the
  factory; ask a test lab.
- The OPS243 (24 GHz) is outside this page. Its rules are collected in
  [#543](https://github.com/open-flight/openflight/issues/543).

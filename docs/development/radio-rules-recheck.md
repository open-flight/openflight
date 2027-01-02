# Radio Rules Re-check

A hand-off for re-reading the sources behind
[Radio rules by country](../iwr6843/radio-rules.md). Run it every two months.
It is written so an AI coding agent (Claude Code or similar) can follow it
without other context, and a person can follow it just as well.

| | |
|---|---|
| Last run | 2027-01-02 |
| Next run | 2027-03-02 |
| Band | 57-64 GHz (the IWR6843 tunes 60-64 GHz) |
| What we transmit | See "What the radar transmits" on the country page |

## Task

Find out whether any rule the country page rests on has changed since the last
run, and update the page to match. Then report what changed.

## Rules For The Run

- Read the regulator's own text. A summary from a test lab, vendor or news
  site is a pointer, never a source.
- If a site refuses automated downloads, do not work around it. Mark the
  source "not read" and list its link for a person to open.
- Never raise a country's status without having read its primary text in this
  run. Lower a status as soon as a text shows a stricter rule, and say so at
  the top of the report.
- Never write that the radar is compliant, certified or approved. Write
  "configured for the limits of <country>; not measured".
- Add no country without a primary source read in this run.
- Do not merge anything. Open a pull request against the branch that holds the
  country page and stop.

## Steps

1. Read `docs/iwr6843/radio-rules.md`. Once `config/radio_regions.toml`
   exists, read it too: it is the file the kiosk uses, and the page must agree
   with it.
2. For every row in [Sources](#sources), open the link and compare the edition
   or date and the quoted rule with the "last seen" column. Note one of:
   unchanged, changed (quote the new text), not read (say why).
3. Look for rule-making that is not in force yet, and report it without
   changing any status:
    - a new edition of CEPT ERC Recommendation 70-03, or a new EU
      implementing decision amending Decision 2006/771/EC;
    - an FCC notice of proposed rulemaking or order on 47 CFR 15.255, and the
      matching changes in Canada (RSS-210), Brazil (Anatel) and Mexico;
    - a revision of ETSI EN 305 550.
4. For each `unverified` country, try its national text
   ([links](#national-texts-not-read-yet)). If it can be read and matches the
   group's rule, the status may become `ok`.
5. Update the country page: the changed rows, the "Rules checked" date, and
   the table at the top of this file. Update `config/radio_regions.toml`
   (`rules_version`, `checked`, changed entries) when it exists. Add a line to
   `docs/changelog.md` under `[Unreleased]`.
6. Open a pull request titled `docs(iwr6843): radio rules re-check YYYY-MM`.
   If nothing changed, the pull request only moves the dates. If a status got
   stricter, also open an issue labelled `radar` that names the country and
   the new rule.
7. Add a row to [Run log](#run-log).

## Sources

"Last seen" is what the 2027-01-02 run read. A different edition, date or
wording is a change to report.

| Countries | Source | Last seen |
|---|---|---|
| EU member states | [Implementing Decision (EU) 2025/105](https://eur-lex.europa.eu/eli/dec_impl/2025/105/oj), Annex, band 74a. EUR-Lex may refuse automated reads; the [Publications Office copy](http://publications.europa.eu/resource/cellar/3285e58c-d933-11ef-be2a-01aa75ed71a1.0006.03/DOC_1) has the same text | 57-64 GHz, non-specific short-range devices, "100 mW e.i.r.p. and a maximum transmit power of 10 dBm", no other condition. One corrigendum (2025-03-26) |
| Estonia | [Regulation 96, annex 4](https://www.riigiteataja.ee/aktilisa/1170/5202/4017/MKM_m15_Lisa4.pdf), sheet 4.32 | 57-64 GHz: e.i.r.p. 100 mW, output power 10 mW, 13 dBm/MHz. Adds the density limit to the EU decision |
| Türkiye | [BTK technical criteria](https://www.btk.gov.tr/s3/web-btk-site/7708c26c-5161-4919-8b3d-daa31d4ac8fb/2026/07/b02b513d-09b2-4035-bc04-64f59d02f707.pdf), decision 2022/K-SYD/245, table 1 row 28 | 57-64 GHz: 100 mW e.i.r.p., 10 mW output power, TS EN 305 550 |
| United Kingdom | [Ofcom IR 2030](https://www.ofcom.org.uk/siteassets/resources/documents/spectrum/interface-requirements/ir-2030.pdf), entry IR2030/1/45. Ofcom refuses automated downloads: a person downloads it | Published 23 October 2026 (version 1.17). 57-64 GHz: "100 mW e.i.r.p.", "13 dBm/MHz e.i.r.p.", "10 dBm transmitter power", EN 305 550 |
| Serbia | [RATEL rulebook of 29.10.2024](https://www.ratel.rs/storage/upload/2024/11/Pravilnik-o-uslovima-dodele-i-koriscenja-radiofrekvencijskog-spektra-po-rezimu-ospteg-ovlascenja-.pdf), annex 1 table 1.1 row n1. Check the [index page](https://www.ratel.rs/sr/evidentiranje-radio-stanica-po-rezimu-opsteg-ovlascenja) for amendments; the 2025 ones were not read | n1 57-64 GHz: "100 mW e.i.r.p.", "10 mW излазна снага предајника", SRPS EN 305 550 |
| Albania | [AKEP frequency use plan](https://akep.al/wp-content/uploads/2023/09/PPF-i-ndryshuar.pdf), section 7.7 (EU decision 2019/1345), band 74a | "100 mW e.i.r.p. dhe energji maksimale transmetimi prej 10 dBm", from 1 January 2020. The national sentence that exempts the band from licensing was not found |
| Bosnia and Herzegovina | [Rule 81/2017](https://sluzbenilist.ba/page/akt/tAb1DAP1Jg8=), Official Gazette 4/18, annex II row 33. Not checked for a later amendment | "100 mW e.i.r.p., a max. izlazna snaga predajnika 10 mW, i gustina snage ograničena na 13 dBm/MHz e.i.r.p.", EN 305 550 |
| Iceland | [Fjarskiptastofa frequency table](https://island.is/s/fjarskiptastofa/tidniheimildir). island.is refuses automated downloads: a person downloads it | File saved 2026-10-02. 57-64 GHz: "Non-specific SRD 57-64 GHz", "CEPT T/R 70-03", "Commison Dec 2006/771/EC + amendments". No limits of its own |
| Moldova | [National frequency table 2025](https://www.arcom.md/files/doc/snmfr/TNABF_RO_2025.pdf), note RN035. [Decision 126/2009](https://www.legis.md/cautare/getResults?doc_id=151823&lang=ro) lists what needs no licence; its annex was not read | 57-64 GHz: "SRD nespecifice", RN035: short-range devices are allowed, secondary, with the technical parameters of ERC/REC 70-03. Decision 126 last amended by decision 47 of 17.11.2025, in force 2026-01-01 |
| New Zealand | [General User Radio Licence for Short Range Devices, Notice 2022](https://gazette.govt.nz/notice/id/2022-go3100). The Gazette page did not load for Claude Code: a person downloads it. Check [RSM's list of notices](https://www.rsm.govt.nz/about/publications/gazette-notices/general-user-radio-licence-gurl-notices) for a newer notice | In force 2022-08-01. 57-71 GHz: 13.0 dBW e.i.r.p. with no special condition; a second row at 25.0 dBW with special condition 22 |
| Norway | [Fribruksforskriften](https://lovdata.no/dokument/SF/forskrift/2012-01-19-77), § 8 (27) | Last amended FOR-2023-04-25-624. 100 mW e.i.r.p. and 10 dBm, "som beskrevet i standarden EN 305 550" |
| Switzerland, Liechtenstein | [RIR1008-31](https://www.ofcomnet.ch/api/rir/1008/31) | Edition 3.0, 2020-01-01. "Max. 100 mW e.i.r.p. at a maximum transmit power of 10 dBm" |
| The `unverified` CEPT countries, and Georgia, Ukraine, Azerbaijan | [ERC Recommendation 70-03](https://docdb.cept.org/document/845), Annex 1 band n1 and the implementation table in Appendix 1 | Edition of October 2026. Row n1, in the table's country order (ALB AND AUT AZE BEL BIH BUL CVA CYP CZE D DNK E EST F FIN G GEO GRC HNG HOL HRV I IRL ISL LIE LTU LUX LVA MCO MDA MKD MLT MNE NOR POL POR ROU S SMR SRB SUI SVK SVN TUR UKR): `YYYN YYYYY YYYYY YYYNY YYLYY YYYYY YYYYY YYYYY YYYYY YN` (46 entries) |
| Australia | [LIPD Class Licence 2025](https://www.legislation.gov.au/F2025L01047/asmade/2025-09-05/text/original/pdf), Schedule 1 item 23 and clause 3 | As made, in force 2025-10-01. 100 mW; transmitter power 10 mW; 13 dBm per 1 MHz |
| South Africa | [Annexure B](https://www.icasa.org.za/uploads/files/Notice-to-amend-Annexure-B-of-the-Radio-Frequency-Spectrum.pdf), Gazette 48643, Notice 1822 of 2023 | 57-64 GHz, non-specific SRD, 100 mW e.i.r.p., EN 305 550. All apparatus type-approved |
| United Arab Emirates | [UWB and SRD Regulations](https://tdra.gov.ae/-/media/About/regulations-and-ruling/EN/UWB-and-SRD-Regulations-50.ashx) | Version 5.0, 2023-10-30. 57-64 GHz, non-specific SRD, 100 mW e.i.r.p. |
| Singapore | [IMDA TS SRD](https://www.imda.gov.sg/-/media/imda/files/regulation-licensing-and-consultations/ict-standards/telecommunication-standards/radio-comms/imdatssrd.pdf), Table 1 row 39b | Issue 1 revision 3, September 2023. 57-64 GHz, 100 mW e.i.r.p., non-specific SRD. The radar-gun exclusion is on row 38c (24 GHz) |
| United States | [47 CFR 15.255](https://www.ecfr.gov/current/title-47/chapter-I/subchapter-A/part-15/subpart-C/subject-group-ECFR2f2e5828339709e/section-15.255)(c)(2). The eCFR versioner API shows the date of the last amendment | Last amended 2023-08-23. (i) 57.0-59.4 GHz: 20 dBm indoor, 30 dBm outdoor. (ii) 57.0-61.56 GHz: 3 dBm, or 20 dBm with 16.5 ms off per 33 ms. (iii) 57.0-64.0 GHz: 14 dBm with 25.5 ms off. Default: -10 dBm conducted, 10 dBm EIRP |
| Canada | [RSS-210](https://ised-isde.canada.ca/site/spectrum-management-telecommunications/en/devices-and-equipment/radio-equipment-standards/radio-standards-specifications-rss/rss-210-licence-exempt-radio-apparatus-category-i-equipment), Annex J.3.2 | Issue 11, 2024-06-25. Same three cases as the US |
| Brazil | [Ato 14158](https://informacoes.anatel.gov.br/legislacao/atos-de-certificacao-de-produtos/2025/2070-ato-14158) (2025), which replaced item 17 of [Ato 14448](https://informacoes.anatel.gov.br/legislacao/atos-de-certificacao-de-produtos/2017/1139-ato-14448) | Items 17.2.2.1 to 17.2.2.3. Mandatory from 2026-04-06. Upper limit written as below 20 dBm |
| Mexico | [Acuerdo P/IFT/210824/297](https://dof.gob.mx/nota_detalle.php?codigo=5738654&fecha=10/09/2024), Tabla 1 | DOF 2024-09-10. Same three cases as the US. The telecom law of 2025-07-16 keeps the IFT's acts in force; check whether the new regulator (CRT) has reissued it |
| Japan | [Radio Equipment Regulations](https://laws.e-gov.go.jp/law/325M50080000018), article 49-14, item 12 | FMCW at 57-64 GHz: 10 mW, 13 dBm EIRP, transmission-time limiter |
| Taiwan | [LP0002](https://www.rootlaw.com.tw/Attach/L-Doc/A040410001019700-1130206-1000-001.pdf), section 4.13 | Non-fixed field disturbance sensors excluded |
| China | Radar radio management provisions, MIIT 2025 No. 22 | In force 2026-01-01. No radar band between 57 and 71 GHz |
| India | Gazette notifications on licence exemption (G.S.R. 1047(E) of 2018 and later) | Not read. Secondary summaries show only 61-61.5 GHz |
| South Korea | [MSIT notice 2026-70](https://www.law.go.kr/행정규칙/신고하지아니하고개설할수있는무선국용무선설비의기술기준), article 10(4) item 6 | In force 2026-11-19. 57-66 GHz: every device must have its own identification code, except fixed point-to-point links. The power limits alone would fit |
| Ukraine | [NKEK resolution 361 of 2024](https://nkek.gov.ua/static-objects/nkek/imported_content/66df13f5e5601.pdf), entry 145, as amended by resolution 343 of 2026-07-22 | 2024 text: 57-64 GHz up to 100 mW e.i.r.p., 10 mW for indoor and in-vehicle equipment. The amendment was not read, and CEPT lists the band as not implemented |

## National Texts Not Read Yet

These countries are `unverified`. A person has to read each national rule
before the status changes. Eight countries left this table on 2027-01-02:
seven from texts downloaded by hand, and Türkiye. The links were collected on 2027-01-02. "Opened"
means the page loaded for Claude Code that day; "refused" means the site
turned the download away, so open it in a browser.

What to look for in each text: the 57-64 GHz row for non-specific short-range
devices, its power limits (e.i.r.p., transmit power, any density in dBm/MHz),
and any condition on indoor use, fixed installation or radar.

| Country | Regulator | Text to read | State on 2027-01-02 |
|---|---|---|---|
| Croatia | [HAKOM](https://www.hakom.hr) | [Frequency allocation table](https://www.hakom.hr/hr/tablica-namjene-rf-spektra/238), then the general licence itself through the [general-licence search](https://www.hakom.hr/hr/pretraga-opcih-dozvola/2923) | Opened. The table gives 57-64 GHz to non-specific devices under a general licence and points to ERC 70-03. The licence with the limits was not found. ERC 70-03 marks Croatia "limited" |
| North Macedonia | [AEK](https://aek.mk) | The rulebook on frequencies used without approval, Official Gazette 62/2025, and its 2026 replacement, on [aek.mk](https://aek.mk) | The 2014 rulebook has no 57-64 GHz row. A draft of 24.03.2026 has one: 100 mW e.i.r.p., 10 mW transmitter output. The adopted text was not found |
| Montenegro | [EKIP](https://www.ekip.me) | [Rulebook on frequencies used without approval](https://www.ekip.me/media/documents/general/1753436458_Pravilnik%20o%20radio-frekvencijama%20koje%20se%20mogu%20koristiti%20bez%20odobrenja%20za%20koriscenje%20radio-frekvencija.pdf), Official Gazette 077/25 | The site did not answer. Nothing read |
| Monaco | Direction des Plateformes et des Ressources Numériques | [Sovereign ordinance 5.356 of 1974](https://legimonaco.mc/tnc/ordonnance/1974/05-02-5.356/index.html), article 4, and the ministerial order it refers to | Opened. Article 4 exempts low-power devices in categories a ministerial order sets. That order was not found |
| San Marino | Settore Telecomunicazioni | [Delegated decree 68/2023](https://www.consigliograndeegenerale.sm/on-line/home/documento17139632.html) | Opened. It covers low-power radio sets for listed uses, in kHz and MHz bands. No 57-64 GHz text found |
| Andorra | Not confirmed | No national text found. [CEPT's page for Andorra](https://docdb.cept.org/implementation/overview/2) | Ask the regulator |
| Vatican City | Direzione delle Telecomunicazioni | No national text found | Ask the regulator |
| Malaysia | [MCMC](https://www.mcmc.gov.my) | [Class Assignment No. 2 of 2025](https://www.mcmc.gov.my/skmmgovmy/media/General/pdf2/Class-Assignment-No-2-of-2025.pdf), the short-range device schedule | Refused. Nothing read |

"Read once" means one reading by Claude Code that nobody has checked. It is
not enough to change a status.

For every European country in the table, CEPT's
[per-country search](https://efis.cept.org/view/search-7003-implementation.do)
shows what the country reported for ERC 70-03 annex 1, band n1.

## Report

End the run with a short report:

1. A table of every source: unchanged, changed or not read.
2. Each change, with the old and new text quoted and what it does to a
   country's status.
3. Rule-making that is not in force yet.
4. The links a person must open by hand.
5. The pull request, and the issue if one was opened.

## Run Log

| Date | Result |
|---|---|
| 2027-01-02 | First run. 61 countries: 33 `ok`, 16 `unverified`, 4 `pending`, 8 `blocked`. Not read: Ofcom IR 2030, New Zealand's Gazette notice, Malaysia's class assignment, India, South Korea |
| 2027-01-02 | Seven national texts downloaded by hand and read: United Kingdom, New Zealand, Serbia, Albania, Bosnia and Herzegovina, Iceland, Moldova. Now 40 `ok`, 9 `unverified`, 4 `pending`, 8 `blocked`. The files for Croatia, San Marino and Türkiye held no 57-64 GHz limits |
| 2027-01-02 | Third pass. Türkiye read: now 41 `ok`, 8 `unverified`, 4 `pending`, 8 `blocked`. South Korea read and still `blocked`: devices need an identification code. Estonia adds a density limit. Ukraine's 2024 list contradicts CEPT; its 2026 amendment was not read |

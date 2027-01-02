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
| Sweden | [PTSFS 2025:1](https://pts.se/contentassets/b05c8a7d01a64783aafc6a19e1b78590/ptsfs-2025-1-foreskrifter-om-undantag-fran-tillstandsplikt-for-anvandning-av-vissa-radiosandare.pdf), 3 kap. 236 § | In force 2025-03-17. "Högsta utstrålad effekt: 100 mW e.i.r.p, Högsta sändningseffekt: 10 dBm" |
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
| Mexico | [Acuerdo P/IFT/210824/297](https://dof.gob.mx/nota_detalle.php?codigo=5738654&fecha=10/09/2024), Tabla 1 | DOF 2024-09-10. Same three cases as the US. Check whether the regulator that replaced the IFT in 2025 has reissued it |
| Japan | [Radio Equipment Regulations](https://laws.e-gov.go.jp/law/325M50080000018), article 49-14, item 12 | FMCW at 57-64 GHz: 10 mW, 13 dBm EIRP, transmission-time limiter |
| Taiwan | [LP0002](https://www.rootlaw.com.tw/Attach/L-Doc/A040410001019700-1130206-1000-001.pdf), section 4.13 | Non-fixed field disturbance sensors excluded |
| China | Radar radio management provisions, MIIT 2025 No. 22 | In force 2026-01-01. No radar band between 57 and 71 GHz |
| India | Gazette notifications on licence exemption (G.S.R. 1047(E) of 2018 and later) | Not read. Secondary summaries show only 61-61.5 GHz |
| South Korea | MSIT notice on radio equipment that needs no report (2026-69) | Not read |

## National Texts Not Read Yet

These countries are `unverified`. The links are where a person can read the
national rule; the 2027-01-02 run could not read them.

| Country | Where to look |
|---|---|
| United Kingdom | [Ofcom IR 2030](https://www.ofcom.org.uk/siteassets/resources/documents/spectrum/interface-requirements/ir-2030.pdf), the 57-64 GHz non-specific short-range device entry. Ofcom refuses automated downloads |
| New Zealand | [General User Radio Licence for Short Range Devices, Notice 2022](https://gazette.govt.nz/notice/id/2022-go3100), the 57-71 GHz rows and special condition 22 |
| Malaysia | [Class Assignment No. 2 of 2025](https://www.mcmc.gov.my/skmmgovmy/media/General/pdf2/Class-Assignment-No-2-of-2025.pdf), the 57-64 GHz short-range device entry |
| Croatia, Iceland, Türkiye, Serbia, Albania, Andorra, Bosnia and Herzegovina, Monaco, Moldova, North Macedonia, San Marino, Vatican City, Montenegro | The national regulator's rule on licence-exempt short-range devices. Until it is read, the [ERC 70-03 implementation table](https://docdb.cept.org/document/845) is the only basis |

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

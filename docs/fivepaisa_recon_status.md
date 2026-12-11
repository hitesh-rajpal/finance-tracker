# 5paisa contract note reconciliation

Generated 2026-11-23 19:49 by `scripts/fivepaisa_bulk_recon.py`.

- Notes found: **785**
- Notes parsed: **739** over **645** dates
- Duplicate copies of the same note ignored: **48**
- Parse failures: **0**
- Filename/date mismatches: **0**
- Downloaded range: **2024-01-23 → 2026-11-17**
- Ledger: `Ledger_FY2020-21_to_2026-11-17.xlsx`

## Checks

| Check | Result |
|---|---|
| Ledger day totals | 645 days, **22 mismatch(es)**, **31 sign anomaly(ies)**, 0 day(s) with no bill |
| B/F continuity | 3513 links, **3 break(s)** |
| Closed positions explained | 124 positions, **16 unexplained**, 48 expired |

## Ledger mismatches and sign anomalies

A **sign anomaly** is an exact-magnitude, opposite-sign difference. `note_obligation` is the note's own Payin/Payout Obligation line: where it matches the ledger, the note's Net Amount line is the one with the wrong direction, so the amount itself is fine and only the note presentation is inconsistent.

```
      date segment  notes                 contract_nos  note_total  note_obligation  ledger_total       diff       status
2024-05-09    Cash      2  NM2405099402, ND24050911409  -121742.48       -126817.49    -124362.24    2619.76     MISMATCH
2024-06-24     ALL      2 NM24062411137, 2676120240624  -248639.95       -248605.00    -251434.95    2795.00     MISMATCH
2024-06-24    Cash      2 NM24062411137, 2676120240624  -248639.95       -248605.00    -250037.45    1397.50     MISMATCH
2024-09-05     ALL      2                 IM2409051814     3121.70         -1843.75       6809.20   -3687.50     MISMATCH
2024-09-10     ALL      1                                -10062.50        -10062.50      10062.50  -20125.00 SIGN ANOMALY
2024-09-16     ALL      1                                 -9343.75         -9343.75       9343.75  -18687.50 SIGN ANOMALY
2024-10-23     ALL      1                                -20160.00        -20160.00      20160.00  -40320.00 SIGN ANOMALY
2024-10-24     ALL      1                                 -5070.00         -5070.00       5070.00  -10140.00 SIGN ANOMALY
2024-11-01     ALL      1                                -30587.00        -30587.00      30587.00  -61174.00 SIGN ANOMALY
2024-11-05     ALL      2                 IM2411051326  -107103.63        -74248.50      41393.37 -148497.00     MISMATCH
2024-11-05     FNO      1                                -74248.50        -74248.50      74248.50 -148497.00 SIGN ANOMALY
2024-11-26     ALL      2                 222020241126   -14166.75        -16576.75      18986.75  -33153.50     MISMATCH
2024-11-26     FNO      1                                -16576.75        -16576.75      16576.75  -33153.50 SIGN ANOMALY
2024-12-03     ALL      2                 275020241203  -108638.50       -115048.50     121458.50 -230097.00     MISMATCH
2024-12-03     FNO      1                               -115048.50       -115048.50     115048.50 -230097.00 SIGN ANOMALY
2024-12-04     ALL      2                 252420241204   -44268.25        -49503.25      54738.25  -99006.50     MISMATCH
2024-12-04     FNO      1                                -49503.25        -49503.25      49503.25  -99006.50 SIGN ANOMALY
2024-12-16     ALL      2                 183120241216   -15679.25        -16544.25      17409.25  -33088.50     MISMATCH
2024-12-16     FNO      1                                -16544.25        -16544.25      16544.25  -33088.50 SIGN ANOMALY
2024-12-31     ALL      2                 248220241231    -4212.00         -2722.00       1232.00   -5444.00     MISMATCH
2024-12-31     FNO      1                                 -2722.00         -2722.00       2722.00   -5444.00 SIGN ANOMALY
2025-01-02     ALL      2                 265620250102   -42994.00        -50534.00      58074.00 -101068.00     MISMATCH
2025-01-02     FNO      1                                -50534.00        -50534.00      50534.00 -101068.00 SIGN ANOMALY
2025-01-03     ALL      2                 242220250103     -393.50          -893.50       1393.50   -1787.00     MISMATCH
2025-01-03     FNO      1                                  -893.50          -893.50        893.50   -1787.00 SIGN ANOMALY
2025-01-07     ALL      2                 209920250107   -53780.75        -55395.75      57010.75 -110791.50     MISMATCH
2025-01-07     FNO      1                                -55395.75        -55395.75      55395.75 -110791.50 SIGN ANOMALY
2025-01-14     ALL      2                 161220250114  -142227.75       -142497.75     142767.75 -284995.50     MISMATCH
2025-01-14     FNO      1                               -142497.75       -142497.75     142497.75 -284995.50 SIGN ANOMALY
2025-01-16     ALL      2                 232920250116   -94258.50        -94153.50      94048.50 -188307.00     MISMATCH
2025-01-16     FNO      1                                -94153.50        -94153.50      94153.50 -188307.00 SIGN ANOMALY
2025-01-17     ALL      2                 233320250117   -24889.00        -19189.00      13489.00  -38378.00     MISMATCH
2025-01-17     FNO      1                                -19189.00        -19189.00      19189.00  -38378.00 SIGN ANOMALY
2025-01-20     ALL      2                 210220250120   -35141.25        -34321.25      33501.25  -68642.50     MISMATCH
2025-01-20     FNO      1                                -34321.25        -34321.25      34321.25  -68642.50 SIGN ANOMALY
2025-01-23     ALL      2                 200120250123   -35107.75        -31097.75      27087.75  -62195.50     MISMATCH
2025-01-23     FNO      1                                -31097.75        -31097.75      31097.75  -62195.50 SIGN ANOMALY
2025-01-28     ALL      2                 187520250128   -70207.25        -74407.25      78607.25 -148814.50     MISMATCH
2025-01-28     FNO      1                                -74407.25        -74407.25      74407.25 -148814.50 SIGN ANOMALY
2025-01-31     ALL      2                 197520250131   -56337.75        -55832.75      55327.75 -111665.50     MISMATCH
2025-01-31     FNO      1                                -55832.75        -55832.75      55832.75 -111665.50 SIGN ANOMALY
2025-02-04     ALL      2                 256320250204  -158981.00       -165936.00     172891.00 -331872.00     MISMATCH
2025-02-04     FNO      1                               -165936.00       -165936.00     165936.00 -331872.00 SIGN ANOMALY
2025-02-05     ALL      2                 249520250205   -65736.50        -67076.50      68416.50 -134153.00     MISMATCH
2025-02-05     FNO      1                                -67076.50        -67076.50      67076.50 -134153.00 SIGN ANOMALY
2025-02-19     ALL      1                                -65015.75        -65015.75      65015.75 -130031.50 SIGN ANOMALY
2025-03-05     ALL      1                                -97769.25        -97769.25      97769.25 -195538.50 SIGN ANOMALY
2025-03-12     ALL      1                                -12099.00        -12099.00      12099.00  -24198.00 SIGN ANOMALY
2025-03-17     ALL      1                                -37833.75        -37833.75      37833.75  -75667.50 SIGN ANOMALY
2025-03-18     ALL      1                               -122779.00       -122779.00     122779.00 -245558.00 SIGN ANOMALY
2025-03-19     ALL      1                                -65565.00        -65565.00      65565.00 -131130.00 SIGN ANOMALY
2025-03-20     ALL      1                                -37938.50        -37938.50      37938.50  -75877.00 SIGN ANOMALY
2025-03-24     ALL      1                               -141570.75       -141570.75     141570.75 -283141.50 SIGN ANOMALY
```

## B/F continuity breaks

Either an exchange price adjustment (most often an extraordinary dividend, per SEBI circular SEBI/HO/MRD2/MRD2_DCAP/P/CIR/2022/90) or a position that was closed and re-opened.

```
 prev_date       date                    contract side   qty  prev_close  cur_open  diff           status
2025-06-05 2025-06-06 FUTSTK BANKBARODA 26Jun2025    B  2925      251.31    242.96 -8.35 ADJUSTMENT/ERROR
2025-06-12 2025-06-13      FUTSTK CANBK 26Jun2025    B  6750      115.87    111.87 -4.00 ADJUSTMENT/ERROR
2026-02-12 2026-02-13       FUTSTK NMDC 24Feb2026    B 13500       84.91     82.41 -2.50 ADJUSTMENT/ERROR
```

## Unexplained position closures

A carried position that disappeared without a closing trade on either note and before its expiry.

```
 prev_date       date                    contract side  qty matched_trade                 status
2024-11-14 2024-11-15 FUTSTK BANDHANBNK 28Nov2024    B 2800           NaN NO CLOSING TRADE FOUND
2024-11-14 2024-11-15 FUTSTK BANKBARODA 28Nov2024    B 2925           NaN NO CLOSING TRADE FOUND
2024-11-14 2024-11-15      FUTSTK CANBK 26Dec2024    B 6750           NaN NO CLOSING TRADE FOUND
2024-11-14 2024-11-15 FUTSTK INDUSINDBK 28Nov2024    B  500           NaN NO CLOSING TRADE FOUND
2024-11-14 2024-11-15  FUTSTK LICHSGFIN 26Dec2024    B 1000           NaN NO CLOSING TRADE FOUND
2024-11-14 2024-11-15 FUTSTK MANAPPURAM 28Nov2024    B 3000           NaN NO CLOSING TRADE FOUND
2024-11-14 2024-11-15   FUTSTK RELIANCE 28Nov2024    B  500           NaN NO CLOSING TRADE FOUND
2024-11-14 2024-11-15 FUTSTK TATAMOTORS 28Nov2024    B  550           NaN NO CLOSING TRADE FOUND
2024-11-19 2024-11-20 FUTSTK BANDHANBNK 28Nov2024    B 2800           NaN NO CLOSING TRADE FOUND
2024-11-19 2024-11-20 FUTSTK BANKBARODA 28Nov2024    B 2925           NaN NO CLOSING TRADE FOUND
2024-11-19 2024-11-20      FUTSTK CANBK 26Dec2024    B 6750           NaN NO CLOSING TRADE FOUND
2024-11-19 2024-11-20 FUTSTK INDUSINDBK 28Nov2024    B  500           NaN NO CLOSING TRADE FOUND
2024-11-19 2024-11-20  FUTSTK LICHSGFIN 26Dec2024    B 1000           NaN NO CLOSING TRADE FOUND
2024-11-19 2024-11-20 FUTSTK MANAPPURAM 28Nov2024    B 3000           NaN NO CLOSING TRADE FOUND
2024-11-19 2024-11-20   FUTSTK RELIANCE 28Nov2024    B  500           NaN NO CLOSING TRADE FOUND
2024-11-19 2024-11-20 FUTSTK TATAMOTORS 28Nov2024    B  550           NaN NO CLOSING TRADE FOUND
```

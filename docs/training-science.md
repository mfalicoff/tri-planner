# Training science

What the plan, the scheduler's rules and the nutrition targets rest on, and how strong that backing is. The overall shape follows well-supported research. The exact numbers inside it (penalty weights, session caps, readiness thresholds) are judgment calls, so they are settings, not constants. Change a rule here and in the code together.

Sources were checked against PubMed or the publisher on 2026-12-06.

## Plan and scheduler

| Part of the plan | Backing | Evidence |
| --- | --- | --- |
| About 80% of training easy | Elite endurance athletes do about 80% of sessions at low intensity [2]; runners who added easy volume raced faster [3]. Polarised training beat threshold training in small trials [4, 5], but across studies polarised and pyramidal splits come out about equal [6, 7]. The plan's split is pyramidal. | Good |
| Phases from general to race-specific; 3 loading weeks and 1 recovery week | Periodisation is long-standing coaching practice. The fitness–fatigue model [8] explains why recovery weeks let fitness show. The 3:1 rhythm itself is convention. | Moderate for phases; weak for 3:1 |
| Two-week taper, volume cut 40–60%, intensity and frequency kept | Meta-analysis of tapering [1]. | Good |
| Ramp and fatigue limits (fitness +7 a week, form below −30) | Built on the fitness–fatigue model [8]. The thresholds are rules of thumb; a related load ratio is unreliable for injury prediction [9]. | Weak: settings |
| Swim threshold sets at CSS | Critical swim speed tracks the lactate threshold (r = 0.95) and 400 m speed [10, 11]. | Good |
| Bricks in Build and Peak | Running after cycling costs 1.6–11.6% more energy and changes stride in many triathletes [12, 13]. Direct evidence that bricks improve race results is missing. | Moderate |
| Long-session caps (run about 2 h, ride about 4 h for a 70.3) | Coaching convention, to limit injury risk and recovery cost. | Weak: settings |
| Three heavy strength sessions a week | Heavy strength training improves running and cycling economy [14]. | Good |
| No leg strength the day before a long session; strength on hard days | Strength and endurance training interfere, mainly with running and frequent, long endurance work [15]; the effect on muscle growth alone is smaller than once thought [16]. The exact rules are design choices. | Moderate; rules are judgment |
| Hard days not back to back; one hard session a day | "Hard days hard, easy days easy" from the intensity-distribution literature [2]. | Moderate |
| Readiness from overnight HRV | HRV-guided training helped in small trials [17, 18] and shows a small benefit for VO2max in a meta-analysis [19]. The app's scoring is its own heuristic. | Moderate; scoring weak |
| Weather and other-activity rules | Safety and the athlete's routine. | Not science |

## Training load

Training load (`src/tri_planner/load.py`) puts every session on one scale, the training stress score (TSS): hours × IF² × 100, where the intensity factor IF is the session's fraction of threshold, so an hour at threshold is 100 [28]. Each activity is scored with the best data it has, in this order.

| Part of the load model | Backing | Evidence |
| --- | --- | --- |
| Rides with a power meter and a known FTP: IF = normalised power / FTP. Normalised power is the 4th-power mean of the 30-second rolling average. | Coggan's power-based model [28]. Widely used in coaching; its scaling was not validated in controlled trials. | Moderate |
| Runs with a known threshold pace: IF = speed / threshold speed, squared like power | The same model applied to pace (coaching software convention). Flat-ground speed; hills are not adjusted yet. | Weak |
| Swims with a known CSS: IF = speed / CSS speed, **cubed**, because drag grows steeply with speed | Coaching software convention; CSS itself tracks threshold well [10, 11]. | Weak |
| Otherwise heart rate: IF = (average − resting) / (threshold − resting), the share of the heart rate reserve [29] up to threshold, capped at 1.5 | Threshold from Garmin's zones: its lactate threshold heart rate, else the floor of zone 5, else 90% of the maximum. Resting from Garmin's zones or the median of the last 14 days. Average heart rate understates intervals. | Weak: a heuristic |
| Strength, other activities, and anything without power, pace or heart rate: duration × perceived effort | Session RPE (duration × perceived effort) tracks heart-rate-based load across many kinds of exercise [30]. Effort comes from the other activity's intensity in Settings when its name matches, else moderate (strength, other) or easy (swim, bike, run). | Moderate for the method; defaults are judgment |
| Planned sessions: duration × IF² × 100 with easy 0.65, moderate 0.8, hard 0.9 (42, 64 and 81 per hour); a race at 0.95 up to 1.5 h, 0.88 up to 3 h, 0.8 up to 6 h, then 0.7 | Rules of thumb for projecting, not measurements. | Weak |
| Fitness = 42-day and fatigue = 7-day exponentially weighted average of daily TSS (each day moves 1/42 and 1/7 of the way); form = fitness − fatigue; both start at zero on the first synced activity | The fitness–fatigue model [8]; the 42 and 7 days are the common convention (the original model fitted constants per athlete). Today counts what was done, or what is planned if nothing is done yet. Race-day form is the form going into race day. | Moderate for the model; constants are convention |

## Nutrition

Nutrition supports the training; it never sets volume or prescribes a diet. Wording stays informational, and the app suggests a sports dietitian when intake stays low for weeks.

| Rule | Backing | Evidence |
| --- | --- | --- |
| Carbohydrate by the day's planned training: 3–5 (rest or under 1 h easy), 5–7 (about 1 h moderate), 6–10 (1–3 h moderate to hard), 8–12 g/kg (over 4 h, and the day before and of a long session) | Joint position of the Academy of Nutrition and Dietetics, Dietitians of Canada and the ACSM [20]. | Good |
| During sessions: water under 1 h; 30–60 g/h for 1–2.5 h; up to 90 g/h beyond, from glucose and fructose | The same position [20]; a single sugar is absorbed at about 60 g/h, mixtures allow about 90 [21]. | Good |
| Practising race fuelling in long sessions | The gut can be trained to absorb more with fewer problems [22]. | Moderate |
| Protein 1.6–2.0 g/kg, over 3–5 meals | Resistance-training gains level off around 1.6 g/kg, up to 2.2 suggested [23]. | Good |
| Fluids 0.4–0.8 L/h, adjusted by sweat rate | Individual plans that keep losses under 2% of body weight [20, 24]; overdrinking risks low blood sodium. | Good |
| Low energy availability note under about 30 kcal/kg of fat-free mass | IOC consensus on relative energy deficiency in sport [25, 26]. The figure comes from short studies in women [27]; it is a guide, not a diagnostic cut-off, and is likely lower for men [26]. Never present it as a hard limit. | Concept good; number is a guide |

## Sources

1. Bosquet L, Montpetit J, Arvisais D, Mujika I (2007). Effects of tapering on performance: a meta-analysis. Med Sci Sports Exerc 39(8):1358–65. https://doi.org/10.1249/mss.0b013e31806010e0
2. Seiler S (2010). What is best practice for training intensity and duration distribution in endurance athletes? Int J Sports Physiol Perform 5(3):276–91. https://doi.org/10.1123/ijspp.5.3.276 (See also Seiler & Kjerland 2006, Scand J Med Sci Sports 16(1):49–56, https://doi.org/10.1111/j.1600-0838.2004.00418.x: about 75% easy in junior skiers.)
3. Esteve-Lanao J, Foster C, Seiler S, Lucia A (2007). Impact of training intensity distribution on performance in endurance athletes. J Strength Cond Res 21(3):943–9. https://doi.org/10.1519/R-19725.1
4. Stöggl T, Sperlich B (2014). Polarized training has greater impact on key endurance variables than threshold, high intensity, or high volume training. Front Physiol 5:33. https://doi.org/10.3389/fphys.2014.00033
5. Rosenblat MA, Perrotta AS, Vicenzino B (2019). Polarized vs. threshold training intensity distribution on endurance sport performance. J Strength Cond Res 33(12):3491–3500. https://doi.org/10.1519/JSC.0000000000002618
6. Silva Oliveira P, Boppre G, Fonseca H (2024). Comparison of polarized versus other types of endurance training intensity distribution on athletes' endurance performance. Sports Med 54(8):2071–95. https://doi.org/10.1007/s40279-024-02034-z
7. Rosenblat MA, Watt JA, Arnold JI, et al. (2025). Which training intensity distribution intervention will produce the greatest improvements in maximal oxygen uptake and time-trial performance in endurance athletes? Sports Med 55(3):655–73. https://doi.org/10.1007/s40279-024-02149-3
8. Calvert TW, Banister EW, Savage MV, Bach T (1976). A systems model of the effects of training on physical performance. IEEE Trans Syst Man Cybern SMC-6(2):94–102. https://doi.org/10.1109/TSMC.1976.5409179
9. Impellizzeri FM, Tenan MS, Kempton T, Novak A, Coutts AJ (2020). Acute:chronic workload ratio: conceptual issues and fundamental pitfalls. Int J Sports Physiol Perform 15(6):907–13. https://doi.org/10.1123/ijspp.2019-0864
10. Wakayoshi K, Ikuta K, Yoshida T, et al. (1992). Determination and validity of critical velocity as an index of swimming performance in the competitive swimmer. Eur J Appl Physiol 64(2):153–7. https://doi.org/10.1007/BF00717953
11. Wakayoshi K, et al. (1992). A simple method for determining critical speed as swimming fatigue threshold in competitive swimming. Int J Sports Med 13(5):367–71. https://doi.org/10.1055/s-2007-1021282
12. Millet GP, Vleck VE (2000). Physiological and biomechanical adaptations to the cycle to run transition in Olympic triathlon. Br J Sports Med 34(5):384–90. https://doi.org/10.1136/bjsm.34.5.384
13. Bonacci J, Green D, Saunders PU, et al. (2010). Change in running kinematics after cycling are related to alterations in running economy in triathletes. J Sci Med Sport 13(4):460–4. https://doi.org/10.1016/j.jsams.2010.02.002
14. Rønnestad BR, Mujika I (2014). Optimizing strength training for running and cycling endurance performance: a review. Scand J Med Sci Sports 24(4):603–12. https://doi.org/10.1111/sms.12104
15. Wilson JM, Marin PJ, Rhea MR, et al. (2012). Concurrent training: a meta-analysis examining interference of aerobic and resistance exercises. J Strength Cond Res 26(8):2293–307. https://doi.org/10.1519/JSC.0b013e31823a3e2d
16. Murach KA, Bagley JR (2016). Skeletal muscle hypertrophy with concurrent exercise training: contrary evidence for an interference effect. Sports Med 46(8):1029–39. https://doi.org/10.1007/s40279-016-0496-y
17. Kiviniemi AM, Hautala AJ, Kinnunen H, Tulppo MP (2007). Endurance training guided individually by daily heart rate variability measurements. Eur J Appl Physiol 101(6):743–51. https://doi.org/10.1007/s00421-007-0552-2
18. Javaloyes A, Sarabia JM, Lamberts RP, Moya-Ramon M (2019). Training prescription guided by heart-rate variability in cycling. Int J Sports Physiol Perform 14(1):23–32. https://doi.org/10.1123/ijspp.2018-0122 (Group differences were not statistically significant.)
19. Granero-Gallegos A, González-Quílez A, Plews D, Carrasco-Poyatos M (2020). HRV-based training for improving VO2max in endurance athletes: a systematic review with meta-analysis. Int J Environ Res Public Health 17(21):7999. https://doi.org/10.3390/ijerph17217999
20. Thomas DT, Erdman KA, Burke LM (2016). Nutrition and athletic performance (joint position of the Academy of Nutrition and Dietetics, Dietitians of Canada and the ACSM). Med Sci Sports Exerc 48(3):543–68. https://doi.org/10.1249/MSS.0000000000000852
21. Jeukendrup A (2014). A step towards personalized sports nutrition: carbohydrate intake during exercise. Sports Med 44(Suppl 1):S25–33. https://doi.org/10.1007/s40279-014-0148-z
22. Jeukendrup AE (2017). Training the gut for athletes. Sports Med 47(Suppl 1):101–10. https://doi.org/10.1007/s40279-017-0690-6
23. Morton RW, Murphy KT, McKellar SR, et al. (2018). A systematic review, meta-analysis and meta-regression of the effect of protein supplementation on resistance training-induced gains in muscle mass and strength in healthy adults. Br J Sports Med 52(6):376–84. https://doi.org/10.1136/bjsports-2017-097608
24. Sawka MN, Burke LM, Eichner ER, et al. (2007). American College of Sports Medicine position stand: exercise and fluid replacement. Med Sci Sports Exerc 39(2):377–90. https://doi.org/10.1249/mss.0b013e31802ca597
25. Mountjoy M, Sundgot-Borgen JK, Burke LM, et al. (2018). IOC consensus statement on relative energy deficiency in sport (RED-S): 2018 update. Br J Sports Med 52(11):687–97. https://doi.org/10.1136/bjsports-2018-099193
26. Mountjoy M, Ackerman KE, Bailey DM, et al. (2023). 2023 IOC consensus statement on relative energy deficiency in sport (REDs). Br J Sports Med 57(17):1073–97. https://doi.org/10.1136/bjsports-2023-106994
27. Loucks AB, Thuma JR (2003). Luteinizing hormone pulsatility is disrupted at a threshold of energy availability in regularly menstruating women. J Clin Endocrinol Metab 88(1):297–311. https://doi.org/10.1210/jc.2002-020369
28. Allen H, Coggan AR, McGregor S (2019). Training and Racing with a Power Meter, 3rd ed. VeloPress. (Training stress score, intensity factor and normalised power.)
29. Karvonen MJ, Kentala E, Mustala O (1957). The effects of training on heart rate; a longitudinal study. Ann Med Exp Biol Fenn 35(3):307–15. https://pubmed.ncbi.nlm.nih.gov/13470504/
30. Foster C, Florhaug JA, Franklin J, et al. (2001). A new approach to monitoring exercise training. J Strength Cond Res 15(1):109–15. https://pubmed.ncbi.nlm.nih.gov/11708692/

# 赛道选择分析 / Track Selection Analysis / Analyse du choix de track

Ahead of Time · Mistral × ClickHouse · Paris, 5 déc. 2026

## 1. 结论 / Recommendation / Recommandation

- **中：** 推荐 Track 1（库存补货）。它与评分标准最契合，数据是公开基准，参考架构可以直接沿用。Track 4 是差异化备选。
- **EN:** We recommend Track 1 (The Inventory Desk). It aligns best with the scoring rubric, uses a well-known public benchmark, and maps directly onto the reference architecture. Track 4 is the differentiated alternative.
- **FR :** Nous recommandons le Track 1 (The Inventory Desk). C'est celui qui correspond le mieux à la grille d'évaluation : il s'appuie sur un benchmark public reconnu et reprend directement l'architecture de référence. Le Track 4 constitue l'alternative différenciante.

## 2. 评分项逐条对照 / Rubric fit / Adéquation à la grille

### 预测与处方质量 / Forecast & prescription quality / Qualité de prévision et de prescription (25)

- **中：** M5（沃尔玛五年销售数据）是标准预测基准。留出最后 28 天做回测，并与季节性朴素预测等基线比较误差。单独列出预测最差的商品并分析原因，回应“对失误保持诚实”。
- **EN:** M5 (five years of Walmart sales) is a standard forecasting benchmark. Hold out the final 28 days for the backtest and compare error against baselines such as seasonal naive. List the worst-forecast items and explain why, which addresses "honesty about the misses."
- **FR :** M5 (cinq ans de ventes Walmart) est un benchmark de prévision de référence. On réserve les 28 derniers jours pour le backtest et on compare l'erreur à des références comme le naïf saisonnier. On liste les articles les moins bien prévus et on explique pourquoi, ce qui répond au critère « honnêteté sur les erreurs ».

### 多 agent 设计 / Multi-agent design / Conception multi-agents (25)

- **中：** 按主办方架构分工：Mistral Large 4 统筹，下设数据、预测、审核、起草四个 agent。拉开差距的关键是审核 agent 真的会拦截：预测区间过宽或订货量超出历史上限时，停下并交给人确认。
- **EN:** Follow the organizers' architecture: Mistral Large 4 orchestrates Data, Forecast, Critic and Drafter agents. The differentiator is a Critic that actually blocks. When the prediction interval is too wide or the order exceeds historical maxima, it stops and hands the decision to a human.
- **FR :** Suivre l'architecture des organisateurs : Mistral Large 4 orchestre les agents Data, Forecast, Critic et Drafter. L'élément différenciant est un Critic qui bloque réellement. Si l'intervalle de prévision est trop large ou si la commande dépasse les maxima historiques, il s'arrête et laisse la décision à un humain.

### 可观测性与评估 / Observability & evaluation / Observabilité et évaluation (20)

- **中：** Langfuse 记录每次运行，至少有一项打分评估，并给出单次运行成本。建议把回测误差直接写入 Langfuse 作为评估分数，这样同时覆盖本项和第一项。
- **EN:** Trace every run in Langfuse, include at least one scored evaluation, and report the cost per run. Logging backtest error as a Langfuse score covers this criterion and the first one at the same time.
- **FR :** Tracer chaque exécution dans Langfuse, inclure au moins une évaluation notée et indiquer le coût par exécution. Enregistrer l'erreur du backtest comme score Langfuse couvre ce critère et le premier en même temps.

### ClickHouse 规模化 / ClickHouse at scale / ClickHouse à l'échelle (15)

- **中：** 10 家门店 × 3,049 个商品，约三万条序列。用 SQL 批量预测，结果写回表中，供后续查询和比较。
- **EN:** 10 stores × 3,049 products gives about 30,000 series. Run forecasts in batch via SQL and write the results back to tables for later querying and comparison.
- **FR :** 10 magasins × 3 049 produits donnent environ 30 000 séries. Lancer les prévisions en lot en SQL et réécrire les résultats dans des tables pour les interroger et les comparer ensuite.

### 决策与影响 / Decision & impact / Décision et impact (15)

- **中：** 用报童模型把分位数预测转换为订货量和服务水平，订货单每一行都附上不确定区间。
- **EN:** Use a newsvendor model to turn quantile forecasts into order quantities at a chosen service level, with the uncertainty interval shown next to every order line.
- **FR :** Utiliser un modèle du vendeur de journaux pour transformer les prévisions par quantiles en quantités à commander selon un niveau de service choisi, avec l'intervalle d'incertitude affiché à côté de chaque ligne de commande.

## 3. 其他赛道 / Other tracks / Autres tracks

- **中：** Track 4（爆发检测）在规模化一项最强（3.7 万亿行），撞题风险低，但“爆发”要自定义标签，回测和处方更难说服评委。Track 5 的数据只有当天的 trace，回测最弱。Track 2 和 Track 3 的序列数量偏少，规模化得分受限。
- **EN:** Track 4 (Breakout Detector) is strongest on scale (3.7 trillion rows) and less crowded. However, "breakout" needs a custom label, which makes the backtest and prescriptions harder to defend. Track 5's data is limited to traces from this event, so its backtest is the weakest. Tracks 2 and 3 have fewer series, which limits the scale score.
- **FR :** Le Track 4 (Breakout Detector) est le plus fort sur l'échelle (3 700 milliards de lignes) et moins disputé. En revanche, la notion de « breakout » exige un label sur mesure, ce qui rend le backtest et les prescriptions plus difficiles à défendre. Les données du Track 5 se limitent aux traces de l'événement, donc son backtest est le plus faible. Les Tracks 2 et 3 comptent moins de séries, ce qui limite la note d'échelle.

## 4. 风险 / Risk / Risque

- **中：** 参考架构几乎就是为 Track 1 设计的，选择它的队伍可能最多。差异化要靠回测的严谨程度、真正会拦截的审核 agent，以及清楚说明失误。
- **EN:** The reference architecture is essentially built for Track 1, so it may be the most crowded. Differentiation must come from backtest rigor, a Critic that genuinely blocks, and transparent reporting of misses.
- **FR :** L'architecture de référence est pratiquement conçue pour le Track 1, qui risque donc d'être le plus disputé. La différenciation viendra de la rigueur du backtest, d'un Critic qui bloque réellement et d'une présentation transparente des erreurs.

---

注 / Note / Remarque：评分标准和赛道信息来自现场幻灯片，赛道比较是我们的判断。Rubric and track details come from the event slides; the track comparison is our own assessment. La grille et les tracks proviennent des slides de l'événement ; la comparaison des tracks relève de notre analyse.

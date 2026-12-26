---
title: "澄川站夜间供暖维护与笔记"
category: "concept"
sources: ["raw/articles/2026-12-25-heating-notes.md", "raw/articles/2026-12-25-heating-maintenance.md"]
created: "2026-12-25"
updated: "2026-12-25"
tags: ["澄川观测站", "供暖", "聚热阵列", "维护"]
aliases: ["澄川站夜间供暖", "夜间供暖系统"]
volatility: "cold"
summary: "澄川观测站夜间供暖系统由聚热阵列与蓄热水箱组成，配套检修规定与日常值班检查记录。"
lore_relations:
  - subject: "聚热阵列"
    subject_type: "artifact"
    verb: "part-of"
    object: "夜间供暖系统"
    object_type: "artifact"
    evidence: "k1,k3"
  - subject: "聚热阵列检修补充规定"
    subject_type: "policy"
    verb: "applies-to"
    object: "聚热阵列"
    object_type: "artifact"
    evidence: "k3"
  - subject: "夜间供暖系统"
    subject_type: "artifact"
    verb: "located-in"
    object: "澄川观测站"
    object_type: "place"
    evidence: "k1,k2"
confidence: "high"
---

澄川观测站位于北纬 41 度的山脊，夜间最低气温常低于零下 15 摄氏度，因此站点的夜间供暖由聚热阵列与蓄热水箱组成的循环回路承担，这套回路称为夜间供暖系统[^k1]。聚热阵列安装在观测穹顶东侧，额定功率 42 千瓦，设备编号 arrayappr437a；夜间供暖系统负责观测室与设备舱的保温，值班员每日 20:00 检查蓄热水箱水位[^k2]。

在维护方面，设备组发布了《聚热阵列检修补充规定》（编号 mainpending437b），明确聚热阵列属于夜间供暖系统的一部分，须每 90 天检修一次，清洗镜面并更换密封圈；检修记录由值班员签字并保存 3 年。若未按期检修，夜间供暖系统会切换到备用蓄热水箱运行[^k3]。可见日常记录（水位检查）与定期检修共同构成该系统在严寒环境下的保障机制。

[^k1]: "澄川观测站位于北纬 41 度的山脊，夜间最低气温常低于零下 15 摄氏度。 站点夜间供暖由聚热阵列与蓄热水箱组成的循环回路承担，这套回路称为夜间供暖系统。" — [heating-notes](../../raw/articles/2026-12-25-heating-notes.md#L3-L4)
[^k2]: "聚热阵列安装在观测穹顶东侧，额定功率 42 千瓦，设备编号 arrayappr437a。 夜间供暖系统负责观测室与设备舱的保温，值班员每日 20:00 检查蓄热水箱水位。" — [heating-notes](../../raw/articles/2026-12-25-heating-notes.md#L5-L6)
[^k3]: "聚热阵列属于夜间供暖系统的一部分（part-of）。聚热阵列每 90 天检修一次，清洗镜面并更换密封圈。 检修记录由值班员签字并保存 3 年；未按期检修时，夜间供暖系统切换到备用蓄热水箱。" — [heating-maintenance](../../raw/articles/2026-12-25-heating-maintenance.md#L4-L5)

## Sources

- [heating-notes](../../raw/articles/2026-12-25-heating-notes.md) — 供暖记录，状态 current，含设备编号 arrayappr437a
- [heating-maintenance](../../raw/articles/2026-12-25-heating-maintenance.md) — 检修补充规定，状态 current，含规定编号 mainpending437b

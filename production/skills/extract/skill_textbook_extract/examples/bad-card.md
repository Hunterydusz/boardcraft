---
card_id: CARD-0101
type: note
title: 反例
tags: 收入
status: pending
created: 2026-12-13
---

# 反例：多处违反卡片契约

## 要点

1. 缺少 source_id，无法回指来源。
2. type 写成 note，不在五类之内。
3. status 写成 pending，不是本仓库的状态机取值。
4. card_id 缺子类前缀，也不足四位序号。
5. 段落标题写成「要点」，board_gen 的 POINT_HEADINGS 里没有它。

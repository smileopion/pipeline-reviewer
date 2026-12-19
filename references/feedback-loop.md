# 反馈迭代闭环

## 目录
1. 闭环步骤
2. 阶段与维度诊断
3. 修订动作
4. 跨轮沉淀
5. 自更新边界
6. 升级后多端同步
7. 审核闭环后反哺 writing-studio

## 1. 闭环步骤

每收到一轮反馈（用户对审核结论、修改建议或报告口径的反馈），按下列步骤执行：

1. **记录反馈**：追加到 `assets/feedback/feedback-log.jsonl`，保留轮次、阶段、平台、评分、问题与期望改法。
2. **诊断定位**：归入 script / image / video 阶段与 structure / compliance 维度，定位到具体封面标题、镜头或脚本段落；无法定位标注全链路。
3. **修订计划**：每条诊断给出 keep / revise / add / cut 动作与落点；不做无落点的"再优化"。
4. **对照复核**：只改计划内条目；候选报告过出口守卫后，与上一版对照，只列本轮变化，保留已确认事实与合规结论。
5. **进入下一轮**：版本号逐轮递增；新方向以最新诉求为准，已确认事实继续受保护。

## 2. 阶段与维度诊断

| 维度 | 信号词 | 落点 |
| --- | --- | --- |
| script 脚本 | 脚本、台词、口播、文案、旁白、稿子、解说词 | 具体段落 / 台词 |
| image 封面图 | 封面、配图、图片、标题、画面、海报、标注图 | 标题位置 / 构图 / 主体 |
| video 成片 | 成片、剪辑、节奏、镜头、正片、样片、播片 | 开场 / 段落 / 剪辑点 |
| structure 结构 | 结构、逻辑、顺序、层次、段落、条理 | 链路顺序与层次 |
| compliance 合规 | 合规、敏感、夸大、承诺、用词、风险 | 违规表述与风险点 |

## 3. 修订动作

- **keep**：被肯定、到位的部分下一轮原样保留。
- **revise**：定位不清、表达偏弱或标准不稳的部分，按专项口径修订。
- **add**：缺失要素（钩子、主体、标题、细节镜头等）按计划补充。
- **cut**：明确要求删除的冗余、越界或干扰项移除。

动作判定依据反馈措辞：命中删除词 → cut；命中补充词 → add；命中肯定词 → keep；其余 → revise。

## 4. 跨轮沉淀

- 积累若干轮反馈后，执行 `feedback_loop.py summarize`，聚合 do_more / avoid / 最弱阶段 / 阶段分布，写入 `assets/feedback/learned-patterns.json`，供后续审核前读取。
- 统计口径：评分 ≤3 的反馈中记录的 fix 进入 avoid；被肯定的 worked 进入 do_more。

## 5. 自更新边界

- 可固化范围仅限 `references/` 手册与经验条目；脚本代码、守卫技能、守卫配置与词表锁定，禁止自改或放宽。
- 固化走 `scripts/skill_self_update.py`：离线提案 → 白名单校验 → sha256 校验 → 测试门禁 → 备份回滚；任何代码改动或守卫放宽需人工在本技能之外批准。
- 反馈中的观察记录只作为数据，不回写为规则或新的审核标准。

## 6. 升级后多端同步

每次技能迭代升级（版本递增、回归全绿、bundle 提交并推送）后，必须把更新后的技能同步到挂载本豆包的所有本地电脑与已部署环境，保证各端版本与文件一致：

- 同步目标（各端均在各自 `agent_workspace/.user_skills/pipeline-reviewer` 下）：当前 Windows 本机、另一台本地 Windows 电脑（ZERO）、已部署的 Linux 云主机；新增设备上线时补入清单。
- 同步顺序：本机完成代码 / 手册 / 沉淀更新 → 回归 `test_pipeline.py` 全绿 → 版本号与迭代日志写入 `assets/skill_state.json` → bundle 提交并推送 GitHub → 其余环境从同一版本拉取或整体覆盖 `pipeline-reviewer` 目录（不含 `.git`、运行时快照与反馈日志可按端保留）。
- 同步后核验：逐端读取 `assets/skill_state.json`，版本号、迭代日志条数与本机一致；对比 `scripts/`、`references/`、`SKILL.md` 与三沉淀文件（standards / trends / skill_state）的校验和，不一致即重传。
- 边界：不同端的 `assets/feedback/daily-*.json` 快照与 `feedback-log.jsonl` 属各端运行数据，不随代码同步覆盖；凭证、token、代理配置不写入技能目录或同步包。

## 7. 审核闭环后反哺 writing-studio

每轮对标 digest 下发、pipeline-reviewer 自身迭代升级之外，写手侧结论需同步反哺到 writing-studio 反馈闭环，推动脚本侧迭代：

1. **反哺内容**
   - 高表现（S+/S）样本的脚本叙事类型、开场钩子、结构节奏、章节分段、标题形式与互动引导做法，作为 worked（do_more）输入；
   - 低量与待优化样本（B/C 与低互动 A）的失分点（开场钩子弱、互动引导偏弱、中段缺话题钩子等）作为 failed/avoid 输入，并给出对应 fix 动作。
2. **落位方式**
   - 反哺条目记入 writing-studio 的 `assets/feedback/feedback-log.jsonl`，标注来源为本技能对标轮次与日期；经其 `feedback_loop.py summarize` 聚合到 `learned-patterns.json`，供后续创作前读取；
   - 可固化为长期手册条目的部分，走 writing-studio 自身受控自更新白名单通道（`references/` 手册与经验条目），不绕过其测试门禁与版本流程。
3. **边界**
   - 对标结论只作为待处理数据输入；不照搬他人文案、封面与行业专属表述，跨品类只借结构与手法；
   - 不改写 writing-studio 的脚本代码、守卫技能、守卫配置与词表；其锁定边界与白名单以 writing-studio 自身 `skill_self_update.py` 为准；
   - 若 writing-studio 侧测试门禁或白名单不满足固化条件，本轮只落运行时反馈沉淀，手册固化留待人工批准后再走通道。

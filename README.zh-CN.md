# boobook-watch（中文说明）

[![test](https://github.com/liyifreddy/boobook-watch/actions/workflows/test.yml/badge.svg)](https://github.com/liyifreddy/boobook-watch/actions/workflows/test.yml)

> 状态：**0.1.0 候选版**。还没发 PyPI、没进公开仓，接口可能还会变。英文说明为准：[README.md](README.md)

让没人看着的 GPU 任务链夜里接着跑，停了一定有人知道。

给租 GPU 机器、夜里跑多步任务（造数据 → 训练 → 评测）的小团队用。唯一目标：**机器不能空着计费而没人知道。**
GPU 机器上只用 Python 标准库（拷一个目录就能用，不用 `pip install`），默认不往外推任何消息，不依赖任何在线服务。

## 做什么

- **GPU 机器上**：每条链一个看门狗，按计划一步步跑。一步只有「自己结束 + 写了完成标志」才算成（只看退出码 0
  不算，日志里的字不算）。每次起新进程前（首跑、崩溃重跑、退路）都核 STOP、盘、这一步的卡（逐卡判）；读不到的卡
  从不当空卡。崩溃（139 / 134 / SIGSEGV / SIGABRT / 137）有限次原样重跑，失败走写死的退路，卡上空转自停，盘低暂停，
  每件事写成一句人话（哪台 · 出了什么事 · 已做了什么 · 要人做什么 · 看哪个文件）。
- **残留进程清扫**：步起的每个进程环境里都带 `BOOBOOK_CHAIN` / `BOOBOOK_STEP`。每次尝试结束、停步、链终点，
  还带标签的进程一律先 SIGTERM 再 SIGKILL 并报告；SIGKILL 后还活着就不再起新的一步。
- **起链前先核计划**：没写 owner、某步缺 name / cmd / done、done 是相对路径、done 所在目录写不进，都拒，说清理由；
  被拒的链在板子上也看得到。
- **重起不丢证据**：上一轮的终态标志改名为 `*.keep_<时刻>` 保留，不删。
- **第一集先跑**（可选）：一步的第一集单独跑，读数文件满足你配的规则（`watchdog.first_episode_require`）才起余下的。
- **本机巡查**：只读，逐台 ssh 读状态，和「应该在跑什么」对照，出一页板子：⛔ 马上管 / ⚠️ 要看 / ✅ 正常；退出码 0 / 1 / 2。
- **常开的小机器做跳板巡查**：同一套巡查，cron 每 30 分钟一次，钥匙只能跑只读探针；本机关着时也有带时刻的记录。
- **卡进场体检和算力底噪**（默认关）：`boobook-intake` 在新目录里跑一个固定协议，指纹前后不变且通过才发凭证；
  开 `intake.require_intake` 后，没凭证的卡不起普通链。`noise.enabled` 记逐集用时、卡上还有谁、带质量标签的基线，
  并在产物旁标出「可能受干扰」的黄色区间。
  开 `intake.enabled` 后体检多一段逐卡硬件检查、坏卡单独标出（见 `docs/plan-schema.md`「Card check」）。
- **争用快照**：每步起止时卡上和 CPU 上还有谁，存在实验目录旁边。

## 部署目录和代码目录分开

你的 `boobook.json`、expect 表（应该在跑什么）、机器清单、巡查输出里都是真机器名：放在你自己的目录里，用
`--config` 指过去。`examples/` 里是同样的文件、用的是编的名字；`tests/test_privacy_scan.py` 会扫整个仓，必须一直是绿的。

## 5 分钟上手（一台 Linux GPU 机器，不用 ssh）

```bash
pip install .                             # 在本目录里；Python ≥ 3.9，不装别的包
                                          # （发到 PyPI 后：pip install boobook-watch）
boobook init                              # 探测 GPU、盘、时区，最多问 4 个问题，
                                          # 生成 ~/boobook-deploy/：配置 + 一条两步的示例链
boobook up local ~/boobook-deploy/plans/hello.json   # 起看门狗，同时登记「这条链应该在跑」
boobook patrol                            # 读机器、出板子；退出码 0 / 1 / 2
cat ~/boobook-deploy/patrol_out/board.md  # 跑着时能看到这条链，大约两分钟后显示 ALL_DONE
```

刚才发生了什么：看门狗跑完第 1 步，等它写出完成标志，核过卡空了，再跑第 2 步，最后写 `ALL_DONE`。
然后故意弄坏它：`boobook box stop --chain hello`，或者删掉一个完成标志再起一次，再跑巡查，板子会写出出了什么事、要你做什么。
`boobook doctor` 列出这台电脑上什么能用（WSL 和容器里列不出 GPU 进程）。

**换成自己的活**：拷一份 `plans/hello.json`，把命令写进 `cmd`，每条命令末尾加 `&& touch "$BOOBOOK_DONE"`（光是退出码 0 不算做完）。
**多台机器**：把 ssh 别名（你自己 `~/.ssh/config` 里的 `Host`；本工具不存地址、端口、钥匙）加进 `~/boobook-deploy/hosts.tsv`，用 `boobook up <别名> 计划`。
**夜里自己电脑要关机**：看 `docs/relay.md`（进阶）。
命令都是 `boobook <子命令>`；原来的 `boobook-<子命令>` 照样能用。
配置见 `docs/config.md`，计划格式见 `docs/plan-schema.md`；消息可选中文（`lang: "zh"`）。
底噪和空卡表见 `docs/noise.md`。
可选、默认关：截止守护、按标记释放、链外任务续一次、巡查附加检查（`docs/config.md`「Optional: deadlines, release, outside jobs, patrol checks」一节）。

## 在本机试各种出错

留残进程、空转自停、退路：`docs/try-local.md`（英文）。

## 怎么用它

一条链怎么挂、怎么接力、谁盯谁：`docs/how-it-works.md`；运行手册：`docs/operating.md`；判链结束 `boobook-done` 和可选的 agent 值守：`docs/steward.md`（中文值守准则例子 `examples/steward_guide.zh.md`）。

长跑里学到的五条做法，和机器上解决不了的那条边界：`docs/operating.md`（英文）。

## 测试

```bash
python3 -m unittest discover -s tests -t tests
bash tests/selftest_1111/run_all.sh   # 重起 / 起链预检 / 崩溃重跑自测
python3 tools/privacy_scan.py         # 发布前必须 0 条
```
本机能测的：离线、单台 Linux、不要 GPU、ssh / scp 用假的。**本机测不到的**：租来的 GPU 机器上一条真链（真
`nvidia-smi`、真 ssh / scp、容器 PID 命名空间、平台停机）和跨网络的跳板巡查。正式用在一批机器上之前，先在一台
租来的机器上跑完一整条链、再让跳板巡查巡一轮。

## 限制

- 看门狗只支持 Linux；巡查可在任何带 ssh 的 POSIX 系统上跑。
- GPU 读数：NVIDIA（`nvidia-smi`）或不读。
- 不给关机命令（`on_chain_end`）就不会关机。
- 体检和算力底噪两个模块是这一版新加的，还没有独立代码审。

## 许可

MIT，见 [LICENSE](LICENSE)。

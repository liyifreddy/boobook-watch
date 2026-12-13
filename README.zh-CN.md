# 🦉 boobook-watch（中文说明）

<p align="center">
  <img src="docs/img/boobook-banner.jpg" width="100%"
       alt="一只澳洲 boobook 猫头鹰夜里守着一排 GPU 机柜，机器人把任务箱一台接一台传下去">
</p>

**让没人看着的 GPU 任务链夜里接着跑，停了一定有人知道。**

🌐 [English](README.md) · **中文** · [Deutsch](README.de.md)

[![test](https://github.com/liyifreddy/boobook-watch/actions/workflows/test.yml/badge.svg)](https://github.com/liyifreddy/boobook-watch/actions/workflows/test.yml) [![PyPI](https://img.shields.io/pypi/v/boobook-watch)](https://pypi.org/project/boobook-watch/)

> 接口可能还会变。英文说明为准。

给租 GPU 机器、夜里跑多步任务（造数据 → 训练 → 评测）的小团队用。唯一目标：**机器不能空着计费而没人知道。**
GPU 机器上只用 Python 标准库（拷一个目录就能用，不用 `pip install`），默认不往外推任何消息，不依赖任何在线服务。

## ✨ 它能做什么

![左：没有猫头鹰，机器人睡着、摔倒没人管、角落里的机器空着计费；右：猫头鹰守着，摔倒的爬起来，任务箱接着传，空机柜关了灯](docs/img/boobook-before-after.jpg)

![六项功能](docs/img/boobook-features.zh.jpg)

<!-- features:start (generated from docs/img/captions.json) -->

**核心**（一直开着）：

- **接力** – 一步做完，下一步才起；卡没空就等. [how-it-works.md](docs/how-it-works.md)
- **自救** – 崩了重跑，残留清干净，不行走退路. [recovery.md](docs/recovery.md)
- **巡查** – 挨台看一遍，出一张板子；可选 agent 值守. [patrol.md](docs/patrol.md) · [steward.md](docs/steward.md)

**可选**（各有一个开关，默认关）：

- **上机检查** – 新卡先查硬件、试跑一段，坏卡不用. [plan-schema.md](docs/plan-schema.md#intake-card-admission)
- **有人占卡** – 账对不上，就是有人占着. [noise.md](docs/noise.md) · [snapshot.md](docs/snapshot.md)
- **收工** – 到点停，标记齐了才关机. [release.md](docs/release.md) · [config.md](docs/config.md#optional-deadlines-release-outside-jobs-patrol-checks-all-off-by-default)

<!-- features:end -->

详细版（英文）：[docs/features-detail.md](docs/features-detail.md)。

## 🧭 部署目录和代码目录分开

你的 `boobook.json`、expect 表（应该在跑什么）、机器清单、巡查输出里都是真机器名：放在你自己的目录里，用
`--config` 指过去。`examples/` 里是同样的文件、用的是编的名字；`tests/test_privacy_scan.py` 会扫整个仓，必须一直是绿的。

## 🚀 5 分钟上手（一台 Linux GPU 机器，不用 ssh）

```bash
pip install boobook-watch                 # Python ≥ 3.9，不装别的包
                                          # （从本仓检出装：pip install .）
boobook init                              # 探测 GPU、盘、时区，最多问 4 个问题，
                                          # 生成 ~/boobook-deploy/：配置 + 一条两步的示例链
boobook up local ~/boobook-deploy/plans/hello.json   # 起看门狗，同时登记「这条链应该在跑」
boobook patrol                            # 读机器、出板子；退出码 0 / 1 / 2
cat ~/boobook-deploy/patrol_out/board.md  # 跑着时能看到这条链，大约两分钟后显示 ALL_DONE
```

刚才发生了什么：看门狗跑完第 1 步，等它写出完成标志，核过卡空了，再跑第 2 步，最后写 `ALL_DONE`。
然后故意弄坏它：`boobook box stop --chain hello`，或者删掉一个完成标志再起一次，再跑巡查，板子会写出出了什么事、要你做什么。用 `box stop` 停掉的链算「已停（人为）」，巡查不再等它跑（细节见 [docs/operating.md](docs/operating.md)）。
已结束的链留在 expect 里的行用 `boobook expect prune` 清（先备份）；`boobook doctor --host H` 查一台机器上的部署全不全（[docs/operating.md](docs/operating.md)）。
`boobook doctor` 列出这台电脑上什么能用（WSL 和容器里列不出 GPU 进程）。

**换成自己的活**：拷一份 `plans/hello.json`，把命令写进 `cmd`，每条命令末尾加 `&& touch "$BOOBOOK_DONE"`（光是退出码 0 不算做完）。
**多台机器**：把 ssh 别名（你自己 `~/.ssh/config` 里的 `Host`；本工具不存地址、端口、钥匙）加进 `~/boobook-deploy/hosts.tsv`，用 `boobook up <别名> 计划`。
**夜里自己电脑要关机**：看 `docs/relay.md`（进阶）。
命令都是 `boobook <子命令>`；原来的 `boobook-<子命令>` 照样能用。
配置见 `docs/config.md`，计划格式见 `docs/plan-schema.md`；消息可选中文（`lang: "zh"`）。
底噪和空卡表见 `docs/noise.md`。
可选、默认关：截止守护、按标记释放、链外任务续一次、巡查附加检查（`docs/config.md`「Optional: deadlines, release, outside jobs, patrol checks」一节）。

## 🧪 在本机试各种出错

留残进程、空转自停、退路：`docs/try-local.md`（英文）。

## 🛠️ 怎么用它

一条链怎么挂、怎么接力、谁盯谁：`docs/how-it-works.md`；运行手册：`docs/operating.md`；判链结束 `boobook-done` 和可选的 agent 值守：`docs/steward.md`（中文值守准则例子 `examples/steward_guide.zh.md`）。

长跑里学到的五条做法，和机器上解决不了的那条边界：`docs/operating.md`（英文）。

## 平台与 agent

| 平台 | 巡查（你的电脑） | 看门（GPU 机器） |
|---|---|---|
| Linux | 🟡 CI（Ubuntu，Python 3.9–3.13）测试绿 | ✅ 2026-11：租的 Linux GPU 机（容器）上连跑多天，经 ssh 起 |
| WSL2 | ✅ 2026-11：从 WSL2 经 ssh 巡查远端 GPU 机 | ✅ 2026-11：本机 GPU 实测（一张消费级卡）；WSL 列不出 GPU 进程，`doctor` 会说明 |
| macOS | 🟡 只用 POSIX（ssh、flock）；没测，没有 CI | ❌ 本机 `up` 只支持 Linux |
| Windows 原生 | ❌ 要 `fcntl` 和 POSIX 进程组；请用 WSL2 | ❌ 同左 |

✅ 实测（附证据）· 🟡 推断（附理由）· ❌ 不支持 · ❔ 没测。「CI」指 GitHub 托管的运行机，不是一台真的该平台机器。

boobook 本身不依赖 code agent。可选的值守跑你配置的命令（`opencode run`、`claude -p` 的例子见 [docs/steward.md](docs/steward.md)）；哪家 agent 真当过值守：❔。

## ✅ 测试

```bash
python3 -m unittest discover -s tests -t tests
bash tests/selftest_1111/run_all.sh   # 重起 / 起链预检 / 崩溃重跑自测
python3 tools/privacy_scan.py         # 发布前必须 0 条
```
本机能测的：离线、单台 Linux、不要 GPU、ssh / scp 用假的。**本机测不到的**：真 `nvidia-smi`、真 ssh / scp、容器 PID 命名空间、平台停机和跨网络的跳板巡查。
**在真机器上试过的**：两台租来的单卡容器机器（一台 NVIDIA L40S、一台 L40）。第一台上，`boobook up` 经 ssh
起的两步链跑到 ALL_DONE，`boobook box stop` 一轮内停了链，经 ssh 巡查的看板和空卡表跟机器对得上，容器看不见的
宿主进程号占的显存显示为「认不出」，体检 4/4 过；第二台上，体检的硬件段和 60 秒 CUDA 负载过了。还没试过：跨网络的
跳板巡查、平台停机、同时很多台。正式用在一批机器上之前，先在你的一台机器上跑完一整条链、再让跳板巡查巡一轮。

## ⚠️ 限制

- 看门狗只支持 Linux；巡查可在任何带 ssh 的 POSIX 系统上跑。
- GPU 读数：NVIDIA（`nvidia-smi`）或不读。
- 不给关机命令（`on_chain_end`）就不会关机。
- 体检和算力底噪两个模块做过独立代码审；真机上体检在上面两台跑过，底噪只在一张定不了基线的卡上跑过（标「unseen」）。

## 相关工具

四个出自同一套工作流的小工具，每个都能单独用。

- [wombat-gate](https://github.com/liyifreddy/wombat-gate)：让共用一个工作树的 agent 排队提交 Git，每次提交只含点名的路径。
- [dingo-pack](https://github.com/liyifreddy/dingo-pack)：在内存上限下给单机上的重活准入，并标出卡在内核里的进程。
- [boobook-watch](https://github.com/liyifreddy/boobook-watch)（本仓）：让租来的机器上无人看守的 GPU 任务链接着跑，停了会告诉你。
- [shepherd-dispatch](https://github.com/liyifreddy/shepherd-dispatch)：由一个调度 agent 在 tmux 里带多个命令行编程 agent，有收件箱，重启后能续起。

## 📄 许可

MIT，见 [LICENSE](LICENSE)。

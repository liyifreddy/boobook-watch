# boobook-watch（中文说明）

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
- **争用快照**：每步起止时卡上和 CPU 上还有谁，存在实验目录旁边。

## 部署目录和代码目录分开

你的 `boobook.json`、expect 表（应该在跑什么）、机器清单、巡查输出里都是真机器名：放在你自己的目录里，用
`--config` 指过去。`examples/` 里是同样的文件、用的是编的名字；`tests/test_privacy_scan.py` 会扫整个仓，必须一直是绿的。

## 上手

```bash
bin/boobook-init ~/boobook-deploy/boobook.json     # 照 examples/boobook.example.json 写一份、填上本机时区（已有的文件不覆盖）；
                                                   # 再改 watch_home、disks、机器清单、lang
bin/boobook-up --config ~/boobook-deploy/boobook.json gpu-a examples/plans/basic.json
bin/boobook-patrol --config ~/boobook-deploy/boobook.json; echo "exit $?"
cat patrol_out/board.md
```
配置见 `docs/config.md`，计划格式见 `docs/plan-schema.md`；消息可选中文（`lang: "zh"`）。
底噪和空卡表见 `docs/noise.md`。
可选、默认关：截止守护、按标记释放、链外任务续一次、巡查附加检查（`docs/config.md`「Optional: deadlines, release, outside jobs, patrol checks」一节）。

## 在本机试一试

不要第二台机器、不要 ssh：一台带 NVIDIA 卡的 Linux（或 WSL2），外加一个装了 PyTorch + CUDA 的 `python3`
（只有演示负载 `examples/local/gpu_load.py` 要它；boobook-watch 本身只用标准库）。

```bash
mkdir -p ~/boobook-try/out && cp examples/local/* ~/boobook-try/
printf 'localhost\tyes\tthis computer\n' > ~/boobook-try/hosts.tsv
C=~/boobook-try/boobook.local.json
bin/boobook-box --config $C start ~/boobook-try/two_steps_gpu.json   # 看门狗登记好才返回
bin/boobook-box --config $C show --chain try_two_steps
bin/boobook-patrol --config $C --home ~/boobook-try/watch; cat ~/boobook-try/patrol_out/board.md
until scripts/chain_done.sh ~/boobook-try/watch try_two_steps; do sleep 10; done
bin/boobook-box --config $C start ~/boobook-try/idle_and_leftover.json
until scripts/chain_done.sh ~/boobook-try/watch try_idle_and_leftover; do sleep 10; done
bin/boobook-patrol --config $C --home ~/boobook-try/watch; cat ~/boobook-try/patrol_out/board.md
```
应该看到（`~/boobook-try/watch/<链>/events.log` 和板子上）：
- `try_two_steps`：s1 占 2 GB 跑 90 s（`status.json` 里有卡的利用率和显存），s2 接着跑，`ALL_DONE`，
  一条 ⚠️「链跑完了，卡空着」。
- `try_idle_and_leftover`：s1 留下一个不理 SIGTERM 的子进程 → ⛔ `step_residue`「… SIGKILL for 1」，s2 照起；
  s2 占着卡不干活 → 2 分钟后 ⚠️ 空转自停、跑退路，`ALL_DONE`，写明用了退路。

说明：`boobook.local.json` 里的 `patrol.ssh` 是 `sh -c 'shift; exec "$@"'`，扔掉主机名、在本机跑探针，所以测到的是
探针、判定和板子，不是 ssh。`display_tz` 留空：用本机时区，看门狗会提一句。同时驱动桌面的卡本来就占 1–2 GB、
利用率时不时跳一下，所以这份配置把 `empty_mem_mb` 调到 2500、`idle_util` 调到 25；租来的无桌面机器用缺省值。
WSL 下 `nvidia-smi` 列不出 GPU 进程：快照里没有 GPU 进程，算力底噪也看不见别人的进程（见 CHANGELOG 已知问题）。
在 WSL2 + 一张 RTX 4060 Laptop（8 GB）上用 0.1.0 走过一遍。

## 怎么用它：长跑里学到的五条

一条链怎么挂、怎么接力、谁盯谁：`docs/how-it-works.md`；运行手册：`docs/operating.md`；判链结束 `boobook-done` 和可选的 agent 值守：`docs/steward.md`（中文值守准则例子 `examples/steward_guide.zh.md`）。

1. **「会话」也要看门，不只看链。** 在机器上起活的 agent 或人，在机器上留标记文件（`<名字>_DONE`、`STOP_<名字>`）
   和一个硬停守护（到点停新集、到点硬停、写截止日志）。决定这台机器的人读标记，不读进程表。
2. **关机由标记驱动，不由人记。** 机器上一个小循环只认 `RELEASE_READY` 才释放自己；这个标记只在备份核过、
   而且标记之后没有新文件时才写。聊天里一句「可以关了」不算。
3. **定时逐卡实读。** 巡查之外，定时读每张卡（利用率 > 5% 的卡数、盘剩余、会话 / 进程数），出一张空卡表，
   空着的立刻派活。
4. **要关的机器，先停看门的东西。** 核对 / 回核不放在马上要关的机器上；暂停某类调用（上传、某个 API）时，
   定时脚本和等标记的自动脚本要一起停。
5. **收工清本机的后台轮询。** 一次性的 `until ssh host test -e FLAG; do sleep 30; done` 在机器释放后会一直空转。
   收工时列出本机还指向已释放机器的后台循环，停掉。

**机器上解决不了的边界：** 平台因欠费或维护停机时，机器上的看门狗跟着一起死，什么也报不出来。只有本机巡查或跳板巡查
能发现（「连不上」）。至少留一个在跑；不要指望机器之间互相看。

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

首次公开发布前定。

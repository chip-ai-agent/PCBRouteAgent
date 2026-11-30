[English](README.md) | **简体中文**

# PCBRouteAgent：面向 PCB 布线的 LLM 智能体，布线引擎可插拔

[![arXiv](https://img.shields.io/badge/arXiv-2611.08175-b31b1b.svg)](https://arxiv.org/abs/2611.08175)
[![License: BSD 3-Clause](https://img.shields.io/badge/License-BSD_3--Clause-blue.svg)](LICENSE)

Yue Zhang, Jilei Sun, Liqiang Jing, Yijie Wei, Ruohan Yang

[论文](https://arxiv.org/abs/2611.08175) | [项目主页](https://chip-ai-agent.github.io/research/pcbrouteagent)

PCBRouteAgent 用两个协作的角色给印制电路板布线。**全局规划器（Global）** 是一个 LLM，它同时看板子的图像和
结构化数据，决定策略：哪些连接走哪里、走哪些层、按什么顺序。**详细执行器（Detailed）** 在真实的布线工具里
把计划落实；放不下时返回结构化的证据，规划器据此修改计划。

布线工具是插件。智能体只面向一套接口，每个工具各自实现它，所以同一个智能体可以给 KiCad 的板子、
Allegro 的板子，或者你自己接入的工具里的板子布线。

<p align="center"><img src="docs/assets/method.png" alt="方法总览" width="100%"></p>

本仓库延续了论文
[PCBRouteAgent: How Close Are LLM Agents to Becoming PCB Routing Engineers?](https://arxiv.org/abs/2611.08175)
所发布的代码。论文实验运行在 KiCad 引擎上，用同样的命令即可复现（见[复现论文](#复现论文)）。

## 引擎

| 引擎 | 板子文件 | 布线方式 | 状态 | 文档 |
|---|---|---|---|---|
| `kicad` | `.kicad_pcb` | KiCad 的推挤布线器，通过 [PCBWorld](https://github.com/LGAI-Research/PCBWorld) 的无界面构建驱动 | 完整；论文使用的引擎 | [kicad.md](docs/engines/kicad.md) |
| `allegro` | `.brd` | 通过 SKILL 桥驱动 Cadence Allegro PCB Editor：逐跳布线；有 license 时还可使用 Allegro PCB Router | **实验性**：已对协议级假桥测试；SKILL 桥的命令在 OrCAD X 26.1 上手工核对过 | [allegro_zh.md](docs/engines/allegro_zh.md) |
| `sim` | `.simboard.json` | 纯 Python 的内存板子 | 完整；用于测试、演示和引擎开发 | [sim.md](docs/engines/sim.md) |

引擎按板子文件的后缀选择；`--engine 名字` 或环境变量 `ROUTEAGENT_ENGINE` 可以覆盖。

```bash
python -m route_agent.cli.pipeline engines      # 列出引擎
python -m route_agent.cli.pipeline status       # 本机装了什么
```

## 快速开始

这一步不需要任何 EDA 工具。需要 Python 3.12 或更新版本。

```bash
git clone -b multi-engine https://github.com/chip-ai-agent/PCBRouteAgent.git && cd PCBRouteAgent
pip install -e .
python -m route_agent.cli.pipeline bench examples/demo.simboard.json --out runs/demo
```

这会在 `sim` 引擎上用确定性执行器、不调用模型地布通演示板。它打印一行结果（`edges 8/8 … clean_pass=True`），
并在 `runs/demo/` 写出：

| 文件 | 内容 |
|---|---|
| `routed.simboard.json` | 布好的板子 |
| `bench_report.json` | 评分、每个网络的结果和完整的执行记录 |
| `snapshot.json`、`guide_baseline.json` | 规划器看到的内容，以及被执行的计划 |

## 使用模型

不用模型时，第一版计划由代码算出，失败的连接会被跳过。用模型时，全局规划器根据执行器给出的证据，
对失败的连接重新规划。

```bash
pip install -e ".[llm]"
mkdir -p ~/.config/routeagent && cp .env.example ~/.config/routeagent/env && chmod 600 ~/.config/routeagent/env
# 把你的 key 写进这个文件，然后：
python -m route_agent.cli.pipeline status --probe
python -m route_agent.cli.pipeline bench examples/demo.simboard.json --out runs/demo-llm \
    --provider anthropic --model claude-opus-5-5
```

`--provider` 可选 `anthropic`、`openai` 或 `none`（默认）。模型调用由服务商计费；
`scripts/api_spend.py RUN_DIR` 可以报告一次运行的用量。

## KiCad

```bash
git clone -b multi-engine --recurse-submodules https://github.com/chip-ai-agent/PCBRouteAgent.git && cd PCBRouteAgent
(cd third_party/PCBWorld && bash tools/setup/setup_all.sh)      # 构建引擎；见其 docs/QUICKSTART.md
conda activate pcbworld
pip install -e ".[llm]"
python -m route_agent.cli.pipeline bench BOARD_unrouted.kicad_pcb --out runs/one \
    --provider anthropic --model claude-opus-5-5 --reward-config drc_dense_errors_only_eval
```

已有 PCBWorld 检出时，设置 `PCBWORLD_ROOT=/path/to/PCBWorld`。保存的板子用 PCBWorld 官方评估器评分。

## Allegro

```bash
export ROUTEAGENT_ALLEGRO=/path/to/allegro        # 不在 PATH 里时
python -m route_agent.cli.pipeline bench board.brd --out runs/brd --routing auto
```

`--routing auto`（默认）在 Allegro PCB Router 可用时先用它布整条网络，剩下没布通的用逐跳方式补；
`--routing hops` 从不使用自动布线器；`--routing router` 要求必须有它。

Allegro 支持目前是实验性的，详见 [docs/engines/allegro_zh.md](docs/engines/allegro_zh.md)。

注意：Allegro 的 API 经常不稳定。如果运行超时，可能需要重试；这是 Allegro 一侧的问题，我们这边无法优化。

## 复现论文

```bash
export PCBWORLD_DATA_ROOT=/path/to/datasets       # PCBWorld-Bench 测试集，用 PCBWorld 的工具准备
scripts/run_pcbworld.sh -m claude-opus-5-5                # D2、D3-A、D3-B、D3-C
scripts/run_pcbworld.sh -m claude-haiku-5-5 -s d3b        # 单个数据集
scripts/run_pcbworld.sh -m none -s "d3b d3c"              # 不调用模型
python scripts/summarize.py runs/<run>                    # 已完成运行的结果表
```

脚本在 KiCad 引擎上布所选数据集的每块板，用 PCBWorld 官方评估器给每块保存的板子评分，并打印结果表。
选项：`-o DIR` 输出目录，`-n` 只打印命令，`--` 之后的参数传给 `benchset`。

## 接入你自己的引擎

一个布线引擎就是一个类（`EngineDriver`）加一次注册（`EnginePlugin`），可以放在你自己的包里。
能读写数据库但没有可编程布线器的工具，只需要实现六个方法；合规测试套件会告诉你 driver 写对了没有。

- [docs/ADDING_AN_ENGINE_zh.md](docs/ADDING_AN_ENGINE_zh.md)：一步步怎么做
- [docs/ARCHITECTURE_zh.md](docs/ARCHITECTURE_zh.md)：各部分如何配合
- [CONTRIBUTING.md](CONTRIBUTING.md)：怎么跑测试

## 仓库结构

```
route_agent/
  core/        引擎接口（EngineDriver）、智能体使用的会话、引擎注册表
  engines/     kicad、allegro、sim，以及 kit（给只能放裸铜的工具用的基类）
  snapshot/  guide/  global_planner/  prompts/     规划器看到的内容，以及它的计划
  exec/  loop/                                     详细执行器和反馈闭环
  cli/         python -m route_agent.cli.pipeline
  testing/     driver 合规测试套件
configs/board_lists/   scripts/                    论文的测试集划分和端到端运行脚本
docs/        架构、各引擎说明、设计记录
examples/    sim 引擎的演示板
```

## 引用

```bibtex
@misc{zhang2026pcbrouteagentclosellmagents,
      title={PCBRouteAgent: How Close Are LLM Agents to Becoming PCB Routing Engineers?},
      author={Yue Zhang and Jilei Sun and Liqiang Jing and Yijie Wei and Ruohan Yang},
      year={2026},
      eprint={2611.08175},
      archivePrefix={arXiv},
      primaryClass={cs.AI},
      url={https://arxiv.org/abs/2611.08175},
}
```

## 许可证

BSD 3-Clause，见 [LICENSE](LICENSE) 和 [NOTICE.md](NOTICE.md)。布线工具不属于本仓库：
KiCad 通过 PCBWorld 运行，Allegro 通过你自己有 license 的安装运行。

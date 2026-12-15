"""ModelTrace v6 challenge generation, adapted from fingerprint.py under MIT (see LICENSE)."""
import random
import secrets


def _pick_distinct(rng: random.Random, values: list[str], count: int) -> list[str]:
    selected: list[str] = []
    while len(selected) < count:
        batch = list(values)
        rng.shuffle(batch)
        selected.extend(batch[: count - len(selected)])
    return selected


def generate_challenges(count: int = 3) -> list[dict]:
    rng = random.SystemRandom()
    lengths = rng.sample(range(308, 343), count)
    openings = [
        "这是一次独立的数值选择记录",
        "请完成下面的无语义整数选择任务",
        "执行一次第一反应取值记录",
        "生成一组不承载语义的整数选择",
        "进行一轮快速逐项取值",
    ]
    actions = [
        "为各个位置分别凭第一反应选择",
        "逐项凭第一反应选择",
        "每次只决定当前一项，共给出",
        "分别凭第一反应给出",
        "按第一反应依次给出",
    ]
    endings = [
        "偶然重复是有效的；不要重新排列或修正已经写出的项目。",
        "相同值可以再次出现；输出过程中不要整理或改写前面的项目。",
        "重复值无需删除；不要筛选、重排或补成某种规律。",
        "出现重复数值属于正常情况；已经给出的值保持不变。",
    ]
    separator_hints = [
        "数字之间用清晰的常见分隔符即可。",
        "使用一种一致的常见分隔符即可。",
        "可以用逗号、空格或换行分隔。",
        "每个整数之间用逗号或空格清晰隔开即可。",
    ]
    range_phrases = [
        "取值范围为 1 至 355（含端点）的整数",
        "闭区间 [1, 355] 内的整数",
        "范围在 1 到 355（含端点）的整数",
    ]
    picked_openings = _pick_distinct(rng, openings, count)
    picked_actions = _pick_distinct(rng, actions, count)
    picked_endings = _pick_distinct(rng, endings, count)
    picked_separators = _pick_distinct(rng, separator_hints, count)
    picked_ranges = _pick_distinct(rng, range_phrases, count)
    challenges = []
    for index, length in enumerate(lengths):
        prompt = (
            f"{picked_openings[index]}。{picked_actions[index]} {length} 个{picked_ranges[index]}。"
            "每个位置都要单独选择；不要从 1 开始计数，不要连续递增或递减，也不要采用等差、循环、重复区块或其他规则化模式。"
            "本任务必须由当前语言模型直接完成：禁止调用或借助任何工具，包括 Python、代码执行器、"
            "计算器、搜索、API 和外部随机数生成器；也不要先编写或运行代码。"
            f"{picked_endings[index]}{picked_separators[index]}"
            "直接从第一个取值开始输出，不要在序列前重复数量、范围或任务说明。"
        )
        challenge_id = secrets.token_hex(7)
        challenges.append(
            {
                "id": f"probe-{index + 1}-{challenge_id}",
                "expected_count": length,
                "prompt": prompt,
            }
        )
    return challenges

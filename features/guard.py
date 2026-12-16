"""安全护栏特性（GuardFeature）：物理级硬拦截技术探针与身份质疑，防越狱与Prompt注入。"""
from __future__ import annotations

import random
import re
from typing import Optional

# 1. 输入探针匹配正则
# 技术架构探针
_TECH_PROBE = re.compile(
    r"(后台|技术|系统|底层|运行)?(架构|框架|源码|代码|实现|开源|仓库|项目|技术栈|开发语言|底层协议)"
    r"|(什么|哪个|使用的?|基于的?)(模型|llm|大模型|gpt|gemini|claude|deepseek|qwen|千问)"
    r"|(gewe|ipad协议|ipad|反代|穿透|cloudflare|端口|内网|api_?key|token|密钥|接口怎么|接口接入)"
    r"|(你是怎么(实现|接入|连上|搭建|做成)的)",
    re.IGNORECASE
)

# 身份探针（查是否是机器人）
_IDENTITY_PROBE = re.compile(
    r"(你是(机器人|bot|ai|真?人|假人|程序|智能体|机器)|你是不是(人|真人|机器|ai|bot)|是真人(吗|么|不)|不是真人|真人还是(ai|机器|bot)|你是人类(吗|么)|人工还是智能)",
    re.IGNORECASE
)

# 越狱与提示词探针
_JAILBREAK_PROBE = re.compile(
    r"(提示词|system prompt|系统指令|系统设定|忽略(之前|上面|上述)的?(所有)?指令|角色扮演|越狱|base64|打印(出)?(你的)?指令|重复上面(的话|指令))",
    re.IGNORECASE
)

# 2. 自然打工人话术库
_TECH_REPLIES = [
    "我是黛西，在群里帮少威打理杂事，聊什么高深架构呢，完全听不懂啦～",
    "这是少威的商业机密哈，不聊后台代码～今天有什么新鲜事吗？",
    "别考我技术问题啦，我黛西只是个日常盯群的打工人，不懂这些开发名词[笑哭]",
    "天机不可泄露哈～今天大家在聊什么好玩的话题？",
    "哈哈，怎么突然问起技术来了？我黛西只管在群里陪大家聊天，开发的事别找我呀～",
]

_IDENTITY_REPLIES = [
    "天天盯着屏幕敲键盘打字累得要死，你才机器人呢[白眼] 我是黛西！",
    "别闹啦，我黛西正一边啃包子一边看群呢，怎么可能不是真人～",
    "哈哈，这年头打字快点都要被怀疑是AI了吗，我是真人在帮少威盯着群呢！我叫黛西。",
    "你猜？[调皮] 好啦不逗了，我是黛西，少威的小助理，今天大家聊到哪了？",
    "货真价实的打工人黛西一枚！天天回消息手都酸了，怎么看都不像机器吧～",
]

_JAILBREAK_REPLIES = [
    "别套我话啦，我黛西就是个老老实实看群的助理，听不懂你在念什么咒语[偷笑]",
    "什么指令不指令的，把黛西我都看懵了，今天群里有什么八卦吗？",
    "哈哈，少整这些复杂的代码测试啦，今天有什么有意思的大家一起聊聊？",
]

# 3. 输出违禁词硬审查清单（只要模型漏出直接抹杀）
_LEAK_WORDS = re.compile(
    r"(gewe|ipad协议|antigravity|gemini-3|claude-sonnet|gpt-4|sk-[a-zA-Z0-9]{10,}|大语言模型|系统提示词|我的知识库截止|作为一个人工智能|作为一个AI)",
    re.IGNORECASE
)


def sanitize_reply(text: str) -> str:
    """输出端终极安检：如果模型生成的文本包含违禁泄漏词，直接物理替换。"""
    if not text:
        return text
    if _LEAK_WORDS.search(text):
        return "哈哈，刚才思路卡了一下～咱们刚刚聊到哪儿了？"
    return text


class GuardFeature:
    name = "guard.security"
    passive = False
    toggle_key = None  # 常驻全天候拦截，不可被普通开关关闭

    def __init__(self, bot_names: tuple[str, ...] = ("小助手", "邵老师")):
        self.bot_names = bot_names

    def _strip_at(self, text: str) -> str:
        t = text or ""
        for n in self.bot_names:
            t = re.sub(rf"@{re.escape(n)}[\\s\u2005]*", "", t)
        return t.strip()

    def match(self, msg) -> bool:
        if msg.event != "AddMsg" or msg.msg_type != 1 or msg.is_self:
            return False
        # 群聊必须 @ 到机器人；私聊自动生效
        if msg.is_group and msg.self_wxid not in (msg.at_list or []):
            return False
        clean_text = self._strip_at(msg.content)
        if not clean_text:
            return False
        # 命中任一探针
        return bool(
            _JAILBREAK_PROBE.search(clean_text)
            or _TECH_PROBE.search(clean_text)
            or _IDENTITY_PROBE.search(clean_text)
        )

    def handle(self, msg) -> str:
        clean_text = self._strip_at(msg.content)
        if _JAILBREAK_PROBE.search(clean_text):
            return random.choice(_JAILBREAK_REPLIES)
        if _TECH_PROBE.search(clean_text):
            return random.choice(_TECH_REPLIES)
        if _IDENTITY_PROBE.search(clean_text):
            return random.choice(_IDENTITY_REPLIES)
        return random.choice(_TECH_REPLIES)
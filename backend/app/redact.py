# 2026-12-07 用户定：本工具自用，日志、告警、排查过程全部保留原文，不做任何脱敏。
# 保留 redact / redact_obj 两个入口，调用方不用改；原脱敏实现备份见会话记录。


def redact(text):
    return text


def redact_obj(value):
    return value

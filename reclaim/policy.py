"""回用班的固定口径。

全班（两台及封班）共用同一口径，重开后口径不变。本工程把口径固定为
`fixed`：开浇时锁定优先使用的回流水份额。`per_meter` 的逐笔优先口径同样
完整实现，切换本常量即可改变全班口径，已封班的旧件仍按件内口径复领。
"""

FIXED = 'fixed'
PER_METER = 'per_meter'

ACTIVE_POLICY = FIXED

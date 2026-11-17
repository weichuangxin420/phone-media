#pragma once
#include <stdbool.h>

/* 只丢弃系统惯性；普通鼠标滚轮的 phase/momentumPhase 均为 0，必须保留。
 * 不按 delta 大小/递减趋势猜测，否则会误杀缓慢的真实双指移动。 */
static inline bool pmd_drop_trackpad_momentum(bool enabled, bool target_window,
                                             bool inside_picture, bool modified,
                                             unsigned long momentum_phase) {
    return enabled && target_window && inside_picture && !modified && momentum_phase != 0;
}

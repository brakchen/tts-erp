from __future__ import annotations

import numpy as np


def near_subset(vectors, hashes, seed: int):
    x = np.asarray(vectors)
    content = np.asarray(hashes)
    unique = np.sort(np.unique(content, return_index=True)[1])
    unique = unique[content[unique] != content[seed]]
    order = np.argsort(-(x @ x[seed]), kind="stable")
    allowed = np.zeros(len(x), dtype=bool)
    allowed[unique] = True
    ordered = np.r_[seed, order[allowed[order]]]
    accepted = np.empty_like(ordered)
    kept = np.empty((len(ordered), x.shape[1]), dtype=x.dtype)
    count = 0
    for start in range(0, len(ordered), 256):
        ids = ordered[start : start + 256]
        block = x[ids]
        if count:
            ok = (block @ kept[:count].T).max(axis=1) < 0.99
            ids, block = ids[ok], block[ok]
        if not len(ids):
            continue
        match = (block @ block.T) >= 0.99
        take = np.ones(len(ids), dtype=bool)
        for index in range(len(ids)):
            if take[index]:
                take[index + 1 :] &= ~match[index, index + 1 :]
        end = count + int(take.sum())
        accepted[count:end] = ids[take]
        kept[count:end] = block[take]
        count = end
    return np.sort(accepted[:count])

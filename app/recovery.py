"""Recovery is an explicit fresh verification, not a replay of uploads."""
from contextlib import closing


def recovery_target(g, ident, expected_prefix):
    if expected_prefix != g.prefix:
        raise ValueError('云端范围已变化，请刷新后重新选择')
    with closing(g.store.db()) as c:
        row = c.execute('select local,cloud,state from jobs where id=?', (ident,)).fetchone()
    if row is None or row['state'] not in ('interrupted', 'blocked', 'cancelled','missed'):
        raise ValueError('仅可重新核验已中断、阻塞或取消的任务')
    return {'local': row['local'], 'cloud': row['cloud'], 'mode': 'verify'}

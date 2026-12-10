"""Return only the account and category choices used by the iPhone shortcut."""
from finova_bridge.web_transaction import choices
from ledger_api.meta import load_metadata


def _menu(entries):
    labels = {}
    used = set()
    for key, label, value in entries:
        candidate = label
        if candidate in used:
            candidate = f'{label} [{key}]'
        while candidate in used:
            candidate += ' ·'
        labels[candidate] = value
        used.add(candidate)
    return labels


def _category_entries(meta, categories, kind):
    keys = [key for key in categories if meta.categories[key].kind == kind]
    for main in keys:
        if meta.categories[main].parent_key in categories:
            continue
        yield main, categories[main], main
        for key in keys:
            if meta.categories[key].parent_key == main:
                yield key, f'{categories[main]} › {categories[key]}', key


def read_shortcut_catalog(store):
    with store.reading() as connection:
        meta = load_metadata(connection)
        catalog = {}
        for title, kind in (('支出', 'expense'), ('收入', 'income')):
            accounts, categories = choices(connection, cards=kind == 'expense', foreign=True)
            account_data = _menu(
                (key, f'{name}（{meta.accounts[key].currency}）',
                 {'帳戶代碼': key, '幣別': meta.accounts[key].currency})
                for key, name in accounts.items()
            )
            category_data = _menu(_category_entries(meta, categories, kind))
            catalog[title] = {'帳戶選項': list(account_data), '帳戶資料': account_data,
                              '分類選項': list(category_data), '分類資料': category_data}
        return catalog

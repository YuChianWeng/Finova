from finova_v2.projection import subcategory_icons


def main(key, icon, *children):
    return {'category_key': key, 'icon': icon,
            'children': [{'category_key': f'{key}.{i}', 'name': name, 'icon': None} for i, name in enumerate(children)]}


def test_each_subcategory_gets_its_own_icon():
    categories = [main('food', 'food', '早餐', '午餐', '晚餐', '點心', '飲料', '水果'),
                  main('transport', 'bus', '捷運公車', '高鐵台鐵'),
                  main('other', 'dots', '洗衣', '剪髮', '自訂一', '自訂二')]
    subcategory_icons(categories)
    icons = [kid['icon'] for cat in categories for kid in cat['children']]
    assert icons[:3] == ['sunrise', 'sun', 'moon']
    assert len(icons) == len(set(icons))
    assert not set(icons) & {'food', 'bus', 'dots'}


def test_saved_icon_wins_and_is_not_reused():
    categories = [main('food', 'food', '早餐', '晚餐')]
    categories[0]['children'][1]['icon'] = 'sunrise'
    subcategory_icons(categories)
    assert [kid['icon'] for kid in categories[0]['children']] == ['star', 'sunrise']

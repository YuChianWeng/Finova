"""Inspect and migrate references that can be round-tripped without rewriting history."""
import json

from finance_core import accounts_write as a, write as w
from . import templates
from .web_transaction import choices,account_currency

ACCOUNT_FIELDS = ('account_key','from_account_key','to_account_key','linked_account_key')
RULE_FIELDS = {'type','currency','amount','account_key','category_key','merchant','note','tag_ids','project_id'}


def references(value, fields, keys):
    if isinstance(value,dict):
        return any((key in fields and item in keys if isinstance(item,str) else False)
                   or references(item,fields,keys) for key,item in value.items())
    if isinstance(value,list):
        return any(references(item,fields,keys) for item in value)
    return False


def snapshot(c, field, *keys, goals=False):
    fields=ACCOUNT_FIELDS if field=='account_key' else ('category_key','fee_category_key')
    result={'templates':[],'rules':[]}
    if goals:
        result['goals']=a.rows(c,'SELECT * FROM savings_goals WHERE linked_account_key IN (?,?) ORDER BY goal_id',keys)
    for (key,) in c.execute('SELECT key FROM meta WHERE substr(key,1,?)=? ORDER BY key',(len(templates.PREFIX),templates.PREFIX)):
        item=templates.stored(c,key[len(templates.PREFIX):])
        if not item['deleted'] and item['template'][field] in keys:
            result['templates'].append(item)
    for row in a.rows(c,'SELECT * FROM recurring_rules ORDER BY rule_id'):
        try:
            data=json.loads(row['template_json'])
        except ValueError:
            w._invalid('references','有無法讀取的週期規則，請先核對')
        if not isinstance(data,dict):
            w._invalid('references','有無法讀取的週期規則，請先核對')
        if references(data,fields,keys):
            row['pending']=bool(c.execute("SELECT 1 FROM recurring_occurrences WHERE rule_id=? AND status='pending' LIMIT 1",(row['rule_id'],)).fetchone())
            result['rules'].append(row)
    return result


def plan(c, state, field, source, target):
    changes=[]
    blockers=[]
    for item in state['templates']:
        if item['template'][field]!=source:
            continue
        replacement=dict(item['template'],**{field:target})
        if templates.available(c,replacement):
            blockers.append('範本「'+item['name']+'」在目標設定無法使用')
            continue
        changes.append({'type':'template','id':item['id'],'name':item['name'],'before':item['template'],'after':replacement})
    fields=ACCOUNT_FIELDS if field=='account_key' else ('category_key','fee_category_key')
    for rule in state['rules']:
        data=json.loads(rule['template_json'])
        if not references(data,fields,(source,)):
            continue
        if (data.get(field)!=source or set(data)-RULE_FIELDS or rule['mode']!='confirm' or rule['pending']
                or data.get('type') not in ('income','expense')
                or data.get('project_id') is not None):
            blockers.append('週期規則「'+rule['name']+'」有待確認項目或不支援的設定')
            continue
        replacement=dict(data,**{field:target})
        accounts,categories=choices(c,foreign=True)
        category=c.execute('SELECT kind FROM categories WHERE category_key=?',(replacement.get('category_key'),)).fetchone() if isinstance(replacement.get('category_key'),str) else None
        if (references(replacement,fields,(source,)) or not isinstance(replacement.get('account_key'),str)
                or replacement['account_key'] not in accounts or not category
                or account_currency(c,replacement['account_key'])!=replacement.get('currency')
                or replacement['category_key'] not in categories or category[0]!=replacement['type']):
            blockers.append('週期規則「'+rule['name']+'」無法套用到目標')
            continue
        changes.append({'type':'rule','id':rule['rule_id'],'name':rule['name'],'before':data,'after':replacement})
    for goal in state.get('goals',[]):
        if goal['linked_account_key']!=source:continue
        if account_currency(c,target)!=goal['currency']:
            blockers.append('目標帳戶幣別與存錢目標「'+goal['name']+'」不一致')
            continue
        changes.append({'type':'goal','id':goal['goal_id'],'name':goal['name'],
                        'before':{'account':source},'after':{'account':target}})
    return changes,blockers


def valid_changes(items):
    return type(items) is list and all(type(item) is dict and set(item)=={'type','id','name','before','after'}
        and item['type'] in ('rule','template','goal') and isinstance(item['id'],str)
        and isinstance(item['name'],str) and type(item['before']) is dict and type(item['after']) is dict
        for item in items)


def apply(c, changes, stamp, *, restore=False):
    for change in changes:
        data=change['before' if restore else 'after']
        if change['type']=='template':
            item=templates.stored(c,change['id'])
            item.update(template=data,updated_at=stamp)
            c.execute('UPDATE meta SET value=?,updated_at=? WHERE key=?',
                      (w._canonical_json(item),stamp,templates.PREFIX+change['id']))
        elif change['type']=='rule':
            c.execute('UPDATE recurring_rules SET template_json=?,updated_at=? WHERE rule_id=?',
                      (w._canonical_json(data),stamp,change['id']))
        else:
            c.execute('UPDATE savings_goals SET linked_account_key=?,updated_at=? WHERE goal_id=?',
                      (data['account'],stamp,change['id']))

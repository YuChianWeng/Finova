#!/usr/bin/env python3
"""Build the credential-free Finova shortcut source for Apple signing."""
from argparse import ArgumentParser
from pathlib import Path
import plistlib
from uuid import UUID, uuid5

NAMESPACE = UUID('770520a9-389b-4275-9983-fede373cfd8f')
MARK = '\ufffc'


def ref(name):
    return {'Type':'ActionOutput','OutputName':name,'OutputUUID':str(uuid5(NAMESPACE, name)).upper()}


def variable(name):
    return {'Value':ref(name),'WFSerializationType':'WFTextTokenAttachment'}


def token(*parts):
    text, attachments = '', {}
    for part in parts:
        if isinstance(part,dict):
            index = len(text.encode('utf-16-le'))//2
            attachments[f'{{{index}, 1}}'] = part
            text += MARK
        else:
            text += part
    state = {'string':text}
    if attachments:
        state['attachmentsByRange'] = attachments
    return {'Value':state,'WFSerializationType':'WFTextTokenString'}


def action(identifier, output=None, **fields):
    if output:
        fields = {'UUID':ref(output)['OutputUUID'],'CustomOutputName':output,**fields}
    return {'WFWorkflowActionIdentifier':'is.workflow.actions.'+identifier,
            'WFWorkflowActionParameters':fields}


def ask(name, prompt, default=''):
    return action('ask',name,WFAskActionPrompt=prompt,WFInputType='Text',WFAskActionDefaultAnswer=default)


def dictionary(**items):
    return {'WFSerializationType':'WFDictionaryFieldValue','Value':{'WFDictionaryFieldValueItems':[
        {'WFItemType':0,'WFKey':token(key),'WFValue':token(value)} for key,value in items.items()
    ]}}


def question(index, prompt):
    return {'ActionIndex':index,'Category':'Parameter','ParameterKey':'WFTextActionText','Text':prompt}


def lookup(output, source, key):
    return action('getvalueforkey', output, WFDictionaryKey=key, WFInput=variable(source),
                  WFGetDictionaryValueType='Value')


def choose(output, source, prompt):
    return action('choosefromlist', output, WFInput=variable(source),
                  WFChooseFromListActionPrompt=prompt, WFChooseFromListActionSelectMultiple=False)


def signed_request(name, fields):
    body, encoded, signing_input, proof = (name + suffix for suffix in ('內容','編碼','簽署文字','驗證值'))
    return [
        action('dictionary', body, WFItems=dictionary(**fields)),
        action('base64encode', encoded, WFEncodeMode='Encode', WFBase64LineBreakMode='None', WFInput=variable(body)),
        action('gettext', signing_input, WFTextActionText=token(ref(encoded),'.',ref('Finova 存取碼'))),
        action('hash', proof, WFHashType='SHA256', WFInput=variable(signing_input)),
        action('downloadurl', name, WFURL=token(ref('Finova HTTPS 網址')), WFHTTPMethod='POST', WFHTTPBodyType='JSON',
               WFJSONValues=dictionary(envelope=ref(encoded), proof=ref(proof))),
    ]


def build():
    digits = [f'識別碼第{i}組' for i in range(1, 7)]
    key_parts = ['iphone:', ref(digits[0])]
    for digit in digits[1:]:
        key_parts.extend(('-', ref(digit)))
    entries = [
        action('gettext','Finova HTTPS 網址',WFTextActionText='https://example.invalid/finova-webhook'),
        action('gettext','Finova 存取碼',WFTextActionText='貼上由 Finova 提供的私用存取碼'),
        action('list', '收支類型選項', WFItems=['支出','收入']),
        choose('收支類型', '收支類型選項', '選擇收支類型'),
        *signed_request('Finova 選單', {'event_type': 'finance_shortcut_catalog'}),
        lookup('收支選單', 'Finova 選單', token(ref('收支類型'))),
        lookup('帳戶選項', '收支選單', '帳戶選項'),
        choose('帳戶', '帳戶選項', '選擇帳戶'),
        lookup('帳戶資料表', '收支選單', '帳戶資料'),
        lookup('帳戶資料', '帳戶資料表', token(ref('帳戶'))),
        lookup('帳戶代碼', '帳戶資料', '帳戶代碼'),
        lookup('幣別', '帳戶資料', '幣別'),
        lookup('分類選項', '收支選單', '分類選項'),
        choose('分類', '分類選項', '選擇分類'),
        lookup('分類資料', '收支選單', '分類資料'),
        lookup('分類代碼', '分類資料', token(ref('分類'))),
        action('ask', '金額', WFInputType='Number', WFAskActionPrompt=token('輸入金額（', ref('幣別'), '）'),
               WFAskActionAllowsDecimalNumbers=True, WFAskActionAllowsNegativeNumbers=False),
        ask('記帳名稱','這筆紀錄叫什麼？'),
        ask('備註','備註（可留空）'),
        action('alert', WFAlertActionTitle='送出前確認', WFAlertActionCancelButton=True,
               WFAlertActionMessage=token(ref('收支類型'),' · ',ref('分類'),'\n',ref('記帳名稱'),'\n',
                                         ref('幣別'),' ',ref('金額'),' · ',ref('帳戶'),'\n',ref('備註'))),
        *(action('number.random', digit, WFRandomNumberMinimum=100, WFRandomNumberMaximum=999) for digit in digits),
        action('gettext', '請求識別鍵', WFTextActionText=token(*key_parts)),
        *signed_request('Finova 回覆', {
            'event_type':'finance_transaction','transaction_type':ref('收支類型'),
            'merchant':ref('記帳名稱'),'note':ref('備註'),'amount':ref('金額'),'account':ref('帳戶代碼'),
            'category':ref('分類代碼'),'currency':ref('幣別'),'idempotency_key':ref('請求識別鍵'),
        }),
        lookup('處理狀態', 'Finova 回覆', 'status'),
        lookup('交易編號', 'Finova 回覆', 'transaction_id'),
        action('showresult', Text=token('Finova · ', ref('處理狀態'), '\n交易編號 ', ref('交易編號'))),
    ]
    return {'WFWorkflowName':'Finova 記一筆｜選單修正版','WFWorkflowClientVersion':'2100',
            'WFWorkflowMinimumClientVersion':900,'WFWorkflowMinimumClientVersionString':'900',
            'WFWorkflowTypes':[],'WFWorkflowInputContentItemClasses':[],
            'WFWorkflowHasShortcutInputVariables':False,
            'WFWorkflowIcon':{'WFWorkflowIconStartColor':946986751,'WFWorkflowIconGlyphNumber':59511},
            'WFWorkflowImportQuestions':[question(0,'輸入 Finova 的私用 HTTPS webhook 網址'),
                                         question(1,'輸入 Finova 提供的私用存取碼')],
            'WFWorkflowActions':entries}


def build_notification():
    """Receive notification text from an iOS 27 automation and file a Finova draft."""
    entries = [
        action('gettext','Finova HTTPS 網址',WFTextActionText='https://example.invalid/finova-webhook'),
        action('gettext','Finova 存取碼',WFTextActionText='貼上由 Finova 提供的私用存取碼'),
        action('gettext', '通知內容', WFTextActionText=token({'Type':'ExtensionInput'})),
        *signed_request('Finova 草稿回覆', {'event_type':'finance_notification','body':ref('通知內容')}),
    ]
    return {'WFWorkflowName':'Finova 通知草稿','WFWorkflowClientVersion':'2100',
            'WFWorkflowMinimumClientVersion':900,'WFWorkflowMinimumClientVersionString':'900',
            'WFWorkflowTypes':[],'WFWorkflowInputContentItemClasses':['WFStringContentItem'],
            'WFWorkflowHasShortcutInputVariables':True,
            'WFWorkflowIcon':{'WFWorkflowIconStartColor':946986751,'WFWorkflowIconGlyphNumber':59511},
            'WFWorkflowImportQuestions':[question(0,'輸入 Finova 的私用 HTTPS webhook 網址'),
                                         question(1,'輸入 Finova 提供的私用存取碼')],
            'WFWorkflowActions':entries}


if __name__=='__main__':
    parser = ArgumentParser(description=__doc__)
    parser.add_argument('output',type=Path)
    parser.add_argument('--notification',action='store_true',help='build the notification draft shortcut')
    arguments = parser.parse_args()
    workflow = build_notification() if arguments.notification else build()
    arguments.output.write_bytes(plistlib.dumps(workflow,fmt=plistlib.FMT_BINARY,sort_keys=False))

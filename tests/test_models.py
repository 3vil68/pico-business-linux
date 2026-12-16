#!/usr/bin/env python3
# SPDX-License-Identifier: AGPL-3.0-or-later
"""Headset events, privacy, local icon selection and translation consistency."""
import json,os,sys,ast,string,tempfile,unittest
from pathlib import Path
from unittest.mock import patch
ROOT=Path(__file__).resolve().parents[1]/"app"
sys.path.insert(0,str(ROOT))
import language,headset,devices,business1 as api
class Models(unittest.TestCase):
    def test_roundtrip(self):
        for key,m in headset.MODELS.items():
            self.assertEqual(headset.identify(m.name),key)
            self.assertEqual(headset.identify(m.name.lower().replace(" ","-")),key)
        for bad in (None,False,{},12345,"PICO-99","PRO","PICO 4\nPBS1 REQUEST","Neo3_"+("x"*100)):
            self.assertIsNone(headset.identify(bad))
    def test_privacy(self):
        c=api.Wireless.__new__(api.Wireless)
        c.peer="127.0.0.1"
        c.seen=False
        for model in headset.MODELS.values():
            obj=dict(app_version="1.2.10",sn="secret",device_name="private",model=model.name)
            msg=b"\x8b\x2a"+json.dumps(dict(cmdType=3001,cmdObject=obj)).encode()
            with patch.object(api,"report") as report:
                c.receive(msg,("127.0.0.2",29889))
                report.assert_not_called()
                c.receive(msg,(c.peer,29889))
                c.receive(msg,(c.peer,29889))
                self.assertEqual([x.args for x in report.call_args_list if x.args[0]=="MODEL"],[("MODEL",headset.identify(model.name))])
                self.assertNotIn("secret",str(report.call_args_list))
                self.assertNotIn("private",str(report.call_args_list))
    def test_logo(self):
        for key in ["cachyos","fedora","arch","ubuntu","debian","opensuse-tumbleweed","linuxmint"]:
            self.assertIn(key,devices.logo_names(dict(id=key,logo="")))
        self.assertEqual(devices.logo_names(dict(id="../home",logo="/tmp/x")),[])
    def test_settings(self):
        with tempfile.TemporaryDirectory() as d,patch.object(headset,"CHOICE_FILE",Path(d)/'hmd'),patch.object(language,"LOCATION",Path(d)/'language'),patch.dict(os.environ):
            os.environ.pop('PBS_LANGUAGE',None)
            for key in list(headset.MODELS)+["auto"]:
                headset.choose(key)
                self.assertEqual(headset.selected(),key)
            for value in ("de","en","system"):
                language.save_choice(value)
                self.assertEqual(language.preference(),value)
            with self.assertRaises(ValueError):headset.choose("../unsupported")
            with self.assertRaises(ValueError):language.save_choice("x")
    def test_lang(self):
        for env,key in [({"LANG":"de_AT.UTF-8"},"de"),({"LANG":"en_US.UTF-8","LC_NUMERIC":"de_DE.UTF-8"},"en"),
                        ({"LANGUAGE":"de_CH:en","LANG":"en_GB"},"de"),({"LC_MESSAGES":"de_DE","LANG":"fr_FR"},"de"),({"LANG":"fr_FR"},"en"),({},"en")]:
            self.assertEqual(language.system_language(env),key)
        for lang,msg in (("en","Start Wi-Fi"),("de","WLAN starten")):
            with patch.object(language,"LANG",lang):
                self.assertEqual(language.tr("Start Wi-Fi"),msg)
                self.assertEqual(language.tr("No catalog entry"),"No catalog entry")
        catalog=language._catalog()
        self.assertGreater(len(catalog),240)
        fmt=lambda s:sorted(x[1] for x in string.Formatter().parse(s) if x[1] is not None)
        for k,v in catalog.items():self.assertEqual(fmt(k),fmt(v),k)
        for f in ROOT.glob("*.py"):
            for node in ast.walk(ast.parse(f.read_text())):
                if isinstance(node,ast.Call) and getattr(node.func,"id","")=="tr" and isinstance(node.args[0],ast.Constant):
                    self.assertIn(node.args[0].value,catalog)
    def test_bundled_artwork(self):
        for item in (ROOT/"ui").glob("*.svg"):
            data=item.read_text()
            self.assertNotIn("data:image",data)
            self.assertNotIn("<script",data)
if __name__=="__main__":unittest.main()

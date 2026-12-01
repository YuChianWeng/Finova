"""Protect the existing authentication/write path while extending reads."""
from pathlib import Path
import ast
import hashlib
import json
import unittest

ROOT = Path(__file__).resolve().parents[2]
BASELINE = json.loads(Path(__file__).with_name('baseline.json').read_text())


class RuntimeBoundaryTests(unittest.TestCase):
    def test_writer_gate_owner_and_launcher_remain_byte_identical(self):
        for name, expected in BASELINE['protected_source_sha256'].items():
            with self.subTest(name=name):
                self.assertEqual(hashlib.sha256((ROOT/'runtime'/name).read_bytes()).hexdigest(),expected)

    def test_http_authentication_prefix_and_gated_write_dispatch(self):
        module = ast.parse((ROOT/'runtime/finova_v1/http.py').read_text())
        handler = next(n for n in module.body if isinstance(n,ast.ClassDef) and n.name=='Handler')
        route = next(n for n in handler.body if isinstance(n,ast.FunctionDef) and n.name=='_route')
        index = next(i for i,n in enumerate(route.body) if isinstance(n,ast.Assign) and
                     any(isinstance(t,ast.Name) and t.id=='portal' for t in n.targets))
        shape = ast.dump(ast.Module(body=route.body[:index],type_ignores=[]),include_attributes=False)
        self.assertEqual(hashlib.sha256(shape.encode()).hexdigest(),BASELINE['pre_portal_auth_sha256'])
        post=route.body[index+1]
        self.assertEqual(ast.unparse(post.test),"method == 'POST'")
        body=ast.unparse(post)
        for expression in ('owner.authenticate(headers)','self.server.gate.check()',
                           'self.server.gate.admit()','owner.write_authorization(headers)'):
            self.assertIn(expression,body)
        # No write method is added: lifecycle operations are explicit POSTs.
        self.assertIn("method not in ('GET', 'POST')",ast.unparse(route))

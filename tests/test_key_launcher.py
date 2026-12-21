import os
import unittest
import subprocess
from unittest.mock import patch


@unittest.skipUnless(os.name=="nt","Windows elevation")
class LaunchTests(unittest.TestCase):
    def test_result_errors(self):
        import remote_access as ra
        for status,detail in [(1223,"cancelled"),(125,"Elevation failed"),(1,"Missing PowerShell response")]:
            result=subprocess.CompletedProcess([],status,b"",b"secret")
            with patch.object(ra.ctypes.windll.shell32,"IsUserAnAdmin",return_value=False),patch.object(ra.subprocess,"run",return_value=result):
                message=ra._configure({"action":"key-list"})["error"]
                self.assertIn(detail,message)
                self.assertIn("OpenSSH/key-list",message)
                self.assertNotIn("secret",message)

    def test_no_second_elevation(self):
        import remote_access as ra
        with patch.object(ra.ctypes.windll.shell32,"IsUserAnAdmin",return_value=True),patch.object(
                ra.subprocess,"run",return_value=subprocess.CompletedProcess([],1,b"",b"")) as run:
            ra._configure({"action":"key-list"})
            self.assertIn("-EncodedCommand",run.call_args.args[0])
            self.assertNotIn("-Verb RunAs"," ".join(run.call_args.args[0]))

import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

@unittest.skipUnless(os.name=="nt","Windows SSH handoff")
class ForwardPolicy(unittest.TestCase):
    def setUp(self):
        import remote_access
        self.ra=remote_access
        self.info=dict(host="test",account="wbsm-test",addresses=["127.0.0.1"],ports=[5020],enabled=True)

    def test_host_port_validation(self):
        self.assertEqual(self.ra._forward_target(" example.org ","22"),"example.org:22")
        for host,port in [("*","22"),("0.0.0.0","22"),("localhost","*"),("localhost","65536"),
                          ("127.1","22"),("bad host","22"),("host:22","22"),("a\\nb","22")]:
            with self.assertRaises(ValueError):
                self.ra._forward_target(host,port)

    def test_approved_handoff(self):
        self.info["forwarding"]=dict(mode="approved",targets=["localhost:8765"],share=True)
        mode,data,hint=self.ra._forward_handoff(self.info)
        self.assertEqual(mode,"approved")
        self.assertEqual(data["sshForwarding"]["targets"],["localhost:8765"])
        self.assertIn("sshForwarding.targets",hint)

    def test_handoff(self):
        with patch.object(self.ra,"_browser_handoff",return_value={"status":"not-ready"}):
            self.assertEqual(self.ra._connection_handoff(self.info)["accessStatus"]["sshForwarding"],"disabled")
            self.info["forwarding"]=dict(mode="api",ports=[9876],share=True)
            data=self.ra._connection_handoff(self.info)
            self.assertEqual(data["sshForwarding"]["ports"],[9876])
            self.assertIn("-L 127.0.0.1:",data["aiInstructions"])
            self.assertNotIn("禁止端口转发",data["aiInstructions"])
            self.info["forwarding"]["share"]=False
            self.assertNotIn("sshForwarding",self.ra._connection_handoff(self.info))

    def test_drift(self):
        self.info["forwarding"]=dict(mode="custom",ports=[443],share=True)
        with tempfile.TemporaryDirectory() as tmp,patch.dict(os.environ,{"ProgramData":tmp}):
            file=Path(tmp)/"ssh"/"sshd_config"
            file.parent.mkdir()
            settings="""# BEGIN WindowsBatchScriptManager remote access
Match User wbsm-test
    DisableForwarding no
    AllowTcpForwarding local
    AllowAgentForwarding no
    AllowStreamLocalForwarding no
    X11Forwarding no
    PermitOpen 127.0.0.1:443
# END WindowsBatchScriptManager remote access
"""
            file.write_text(settings)
            self.assertEqual(self.ra._forward_status(self.info)["mode"],"custom")
            file.write_text(settings.replace(":443",":80"))
            self.assertEqual(self.ra._forward_status(self.info)["mode"],"unknown")

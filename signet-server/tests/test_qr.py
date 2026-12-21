import os
import sys
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from signet import qr  # noqa: E402


class QrTest(unittest.TestCase):
    def test_reed_solomon_known_vector(self):
        data = [32, 91, 11, 120, 209, 114, 220, 77, 67, 64, 236, 17, 236, 17, 236, 17]
        self.assertEqual(qr._ec(data, 10), [196, 35, 39, 119, 235, 215, 231, 226, 93, 23])

    def test_shape(self):
        uri = "otpauth://totp/Signet:alice?secret=" + "JBSWY3DPEHPK3PXP" * 2 + "&issuer=Signet&algorithm=SHA1&digits=6&period=30"
        rows = qr.make(uri)
        n = len(rows)
        self.assertEqual((n - 17) % 4, 0)
        self.assertTrue(all(len(r) == n and set(r) <= {"0", "1"} for r in rows))
        finder = ["1111111", "1000001", "1011101", "1011101", "1011101", "1000001", "1111111"]
        self.assertEqual([r[:7] for r in rows[:7]], finder)
        self.assertEqual([r[-7:] for r in rows[:7]], finder)
        self.assertEqual([r[:7] for r in rows[-7:]], finder)
        self.assertEqual(rows[6][8:n - 8], ("10" * n)[:n - 16])          # 타이밍 무늬
        self.assertEqual(rows[n - 8][8], "1")
        self.assertEqual(len(qr.make("A")), 21)
        self.assertEqual(len(qr.make("x" * 213)), 57)
        self.assertEqual(len(qr.make("x" * 287)), 65)
        with self.assertRaises(ValueError):
            qr.make("x" * 288)


if __name__ == "__main__":
    unittest.main()

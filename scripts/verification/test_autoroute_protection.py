"""test_autoroute_protection.py: check that protection catches edits even when a board
stays valid KiCad.

Copyright: GRANDE Robots and Aaron John Sabu
"""

from __future__ import annotations

import unittest
from unittest.mock import MagicMock

from core.compat import strict_zip
from pcb.net_routing.protection import protection_nets


BOARD = """(kicad_pcb
 (layers (0 "F.Cu" signal) (2 "In1.Cu" power) (4 "In2.Cu" power) (31 "B.Cu" signal))
 (setup (stackup (layer "F.Cu" (type "copper") (thickness 0.035))))
 (footprint "TOP" (layer "F.Cu") (uuid "top") (at 1 2)
   (property "Reference" "J1" (at 0 0) (layer "F.SilkS") (uuid "j1")))
 (footprint "BOTTOM" (layer "B.Cu") (uuid "bottom") (at 5 6)
   (property "Reference" "R1" (at 0 0) (layer "B.SilkS") (uuid "r1")))
 (gr_text "IMU" (at 8 9) (layer "F.SilkS") (uuid "label"))
 (gr_line (start 0 0) (end 10 0) (layer "Edge.Cuts") (uuid "edge"))
)"""


# One part as KiCad 9 and a development version before KiCad 10 save it, then as KiCad
# 10 rewrites it.
OLDER_PART = """(net 0 "") (net 1 "GND") (net 2 "VCC")
 (footprint "PART" (layer "F.Cu") (uuid "part") (at 3 4)
   (fp_poly (pts (xy 0 0) (xy 1 0) (xy 1 1)) (layer "F.Cu") (net 2) (uuid "poly"))
   (pad "1" smd rect (at 0 0) (size 1 1) (layers "F.Cu") (net 1 "GND")
     (tenting (front none) (back none)) (uuid "pad"))))"""
NEWER_PART = """(footprint "PART" (layer "F.Cu") (uuid "part") (at 3 4)
   (duplicate_pad_numbers_are_jumpers no)
   (pad "1" smd rect (at 0 0) (size 1 1) (layers "F.Cu") (net "GND") (uuid "pad"))
   (fp_poly (pts (xy 0 0) (xy 1 0) (xy 1 1)) (layer "F.Cu") (net "VCC") (uuid "poly"))))"""


class ProtectedBoardTests(unittest.TestCase):
    """Checks which board and schematic edits the protected state reports."""

    def capture(self, board=BOARD, schematic=b"schematic", movable=None):
        """Capture the protected state of a board and schematic.

        Inputs:
            board: Native KiCad PCB text.
            schematic: Native schematic bytes.
            movable: Footprints allowed to move, or None to fix all placement.
        Outputs:
            The protected state from ``ProtectedState.capture``.
        """
        from pcb.net_routing.protection import ProtectedState

        return ProtectedState.capture(board.encode(), schematic, movable=movable)

    def test_without_a_scope_all_placement_and_the_schematic_are_fixed(self):
        baseline = self.capture()
        self.assertEqual(baseline.differences(BOARD.encode(), b"schematic"), ())
        for uid, at, moved_at in (
            ("top", "(at 1 2)", "(at 1 3)"),
            ("bottom", "(at 5 6)", "(at 7 6)"),
        ):
            moved = BOARD.replace(f'(uuid "{uid}") {at}', f'(uuid "{uid}") {moved_at}')
            self.assertIn(
                "fixed footprints", baseline.differences(moved.encode(), b"schematic")
            )
        self.assertIn("schematic", baseline.differences(BOARD.encode(), b"changed"))

    def test_a_board_of_an_older_kicad_says_to_save_it_again(self):
        with self.assertRaisesRegex(ValueError, "older KiCad .* save it and retry"):
            self.capture(board=BOARD.replace("(uuid ", "(tstamp "))

    def test_a_part_that_a_newer_kicad_writes_in_another_form_is_unchanged(self):
        older, newer = (BOARD.rstrip()[:-1] + part for part in (OLDER_PART, NEWER_PART))
        baseline = self.capture(older)
        self.assertEqual(baseline.differences(newer.encode(), b"schematic"), ())
        for was, now in (
            ("(at 3 4)", "(at 3 5)"),
            ('(net "GND")', '(net "VCC")'),
            ('(net "VCC")', '(net "GND")'),
            ('(net "GND")', ""),
            ("(xy 1 0) (xy 1 1)", "(xy 1 1) (xy 1 0)"),
            ("jumpers no", "jumpers yes"),
            ("(at 0 0) (size", "(tenting (front yes) (back none)) (at 0 0) (size"),
        ):
            with self.subTest(now=now):
                self.assertIn(was, newer)
                self.assertEqual(
                    baseline.differences(
                        newer.replace(was, now).encode(), b"schematic"
                    ),
                    ("fixed footprints",),
                )

    def test_a_net_code_counts_as_the_net_that_the_board_gives_it(self):
        older = BOARD.rstrip()[:-1] + OLDER_PART
        baseline = self.capture(older)
        recoded = older.replace("(net 1 ", "(net 7 ")
        self.assertEqual(baseline.differences(recoded.encode(), b"schematic"), ())
        for was, now in (
            ('F.Cu") (net 1 "GND")', 'F.Cu") (net 2 "VCC")'),
            ('F.Cu") (net 1 "GND")', 'F.Cu") (net 2 "GND")'),
            ("(net 2)", "(net 1)"),
        ):
            with self.subTest(now=now):
                self.assertIn(was, older)
                self.assertEqual(
                    baseline.differences(
                        older.replace(was, now).encode(), b"schematic"
                    ),
                    ("fixed footprints",),
                )

    def test_text_cut_out_of_its_box_is_protected_like_other_text(self):
        text = '(gr_text "REV A" (at 1 1) (layer "F.SilkS" knockout) (uuid "text"))'
        board = BOARD.rstrip()[:-1] + text + ")"
        baseline = self.capture(board=board)
        self.assertEqual(baseline.differences(board.encode(), b"schematic"), ())
        changed = board.replace("REV A", "REV B")
        self.assertTrue(baseline.differences(changed.encode(), b"schematic"))

    def test_movable_parts_may_move_but_board_silkscreen_stays(self):
        from pcb.move_scope import MoveScope

        board = BOARD.replace(
            '(footprint "BOTTOM" (layer "B.Cu")',
            '(footprint "BOTTOM" (locked yes) (layer "B.Cu")',
        )
        baseline = self.capture(board, movable=MoveScope())
        moved = board.replace('(uuid "top") (at 1 2)', '(uuid "top") (at 3 2)')
        self.assertEqual(baseline.differences(moved.encode(), b"schematic"), ())
        locked = board.replace('(uuid "bottom") (at 5 6)', '(uuid "bottom") (at 7 6)')
        self.assertEqual(baseline.differences(locked.encode(), b"schematic"), ())
        kept = self.capture(board, movable=MoveScope.from_config({"locked": False}))
        self.assertIn(
            "fixed footprints", kept.differences(locked.encode(), b"schematic")
        )
        label = moved.replace(
            '(at 8 9) (layer "F.SilkS")', '(at 8 10) (layer "F.SilkS")'
        )
        self.assertIn(
            "front silkscreen", baseline.differences(label.encode(), b"schematic")
        )

    def test_a_bottom_only_scope_fixes_top_parts_and_parts_printing_on_top(self):
        from pcb.move_scope import MoveScope

        scope = MoveScope.from_config({"sides": ["bottom"]})
        baseline = self.capture(movable=scope)
        bottom = BOARD.replace('(uuid "bottom") (at 5 6)', '(uuid "bottom") (at 7 6)')
        self.assertEqual(baseline.differences(bottom.encode(), b"schematic"), ())
        top = BOARD.replace('(uuid "top") (at 1 2)', '(uuid "top") (at 1 3)')
        self.assertIn(
            "fixed footprints", baseline.differences(top.encode(), b"schematic")
        )
        printed = BOARD.replace(
            '(layer "B.SilkS") (uuid "r1")', '(layer "F.SilkS") (uuid "r1")'
        )
        moved = printed.replace('(uuid "bottom") (at 5 6)', '(uuid "bottom") (at 7 6)')
        self.assertIn(
            "fixed footprints",
            self.capture(printed, movable=scope).differences(
                moved.encode(), b"schematic"
            ),
        )

    def test_a_board_without_a_stackup_must_stay_without_one(self):
        stack = '(stackup (layer "F.Cu" (type "copper") (thickness 0.035)))'
        self.assertIn(stack, BOARD)
        bare = BOARD.replace(stack, "")
        baseline = self.capture(bare)
        self.assertEqual(baseline.differences(bare.encode(), b"schematic"), ())
        self.assertEqual(
            baseline.differences(BOARD.encode(), b"schematic"), ("stackup",)
        )
        with self.assertRaisesRegex(ValueError, "stackup"):
            self.capture(BOARD.replace(stack, stack * 2))

    def test_outline_and_stackup_are_protected(self):
        baseline = self.capture()
        changed_edge = BOARD.replace(
            '(end 10 0) (layer "Edge.Cuts")', '(end 11 0) (layer "Edge.Cuts")'
        )
        self.assertIn(
            "outline", baseline.differences(changed_edge.encode(), b"schematic")
        )
        changed_stack = BOARD.replace("(thickness 0.035)", "(thickness 0.07)")
        self.assertIn(
            "stackup", baseline.differences(changed_stack.encode(), b"schematic")
        )

    def test_formatting_changes_do_not_count_as_placement_changes(self):
        rewritten = BOARD.replace("(at 1 2)", "(at 1.000 2.0)")
        self.assertEqual(
            self.capture().differences(rewritten.encode(), b"schematic"), ()
        )


class ProtectedNetTests(unittest.TestCase):
    """Checks which nets a run without a working scope must leave alone."""

    def test_power_mux_configuration_nets_are_protected(self):
        board, mux = MagicMock(), MagicMock()
        mux.GetReference.return_value = "U5"
        mux.GetValue.return_value = "TPS2121RUXR | POWER MUX"
        mux.GetFieldsText.return_value = {"Description": "Power-path selector"}
        pads = [MagicMock(), MagicMock()]
        pads[0].GetNetname.return_value = "TPS_ILM"
        pads[1].GetNetname.return_value = "TPS_SS"
        mux.Pads.return_value = pads
        board.GetFootprints.return_value = [mux]
        board.GetNetsByName.return_value = {}
        self.assertEqual(protection_nets(board), {"TPS_ILM", "TPS_SS"})

    def test_power_monitor_regulator_and_motor_enable_nets_are_protected(self):
        for value, description, net in (
            ("TLV75801PDBVR", "500 mA adjustable timing LDO", "TIMING_LDO_FB"),
            ("TPS3702AX33DDCR", "3V3 window monitor", "FIELD_VALID"),
            ("SN74AHCT1G126DCKR", "Independent motor L_EN buffer", "FIELD_VALID"),
            ("TLV76033DBZR", "USB-derived control supply", "USB_CTRL_3V3"),
            ("INA180A2IDBVR", "Current Sense Amplifier", "SENSE_RAW"),
            ("SN74AHCT244PWR | 8-CH 5V DRIVER", "Timing buffer", "MTI_CLOCKSYNC_DRV"),
            ("SN74AHCT126PWR | 4-CH 5V DRIVER", "Timing buffer", "MTI_SYNCIN_DRV"),
            ("PART | 3.3 V DRIVER", "Field buffer", "TIMING_OUT"),
            ("TUSB320IRWBR | CC SINK", "USB-C UFP controller", "USB_VBUS_DET"),
            ("TS3USB221ARSER", "480 Mbps USB2 data disconnect", "USB_HOST_OE_N"),
            ("TMUX1511PWR", "four SPST switches", "BTS_R_IS_FILT"),
        ):
            with self.subTest(description=description):
                board, part, pad = MagicMock(), MagicMock(), MagicMock()
                part.GetReference.return_value = "U99"
                part.GetValue.return_value = value
                part.GetFieldsText.return_value = {"Description": description}
                pad.GetNetname.return_value = net
                part.Pads.return_value = [pad]
                board.GetFootprints.return_value = [part]
                board.GetNetsByName.return_value = {}
                self.assertIn(net, protection_nets(board))

    def test_motor_encoder_feedback_nets_are_protected(self):
        board = MagicMock()
        board.GetFootprints.return_value = []
        board.GetNetsByName.return_value = {"ENC_A_MCU": None, "ENC_B_RAW": None}
        self.assertEqual(protection_nets(board), {"ENC_A_MCU", "ENC_B_RAW"})

    def test_transistor_terminal_nets_are_protected_without_relying_on_their_names(
        self,
    ):
        board, transistor = MagicMock(), MagicMock()
        transistor.GetReference.return_value = "Q1"
        transistor.GetValue.return_value = "BSS138K"
        transistor.GetFieldsText.return_value = {"Description": "N-channel MOSFET"}
        pads = [MagicMock(), MagicMock(), MagicMock()]
        for pad, name in strict_zip(pads, ("FIELD_VALID", "GND", "U3_OE_N")):
            pad.GetNetname.return_value = name
        transistor.Pads.return_value = pads
        board.GetFootprints.return_value = [transistor]
        board.GetNetsByName.return_value = {}
        self.assertEqual(protection_nets(board), {"FIELD_VALID", "GND", "U3_OE_N"})

    def test_nets_of_esd_efuse_and_supervisor_parts_are_protected(self):
        board = MagicMock()
        diode, efuse, supervisor, ordinary = (
            MagicMock(),
            MagicMock(),
            MagicMock(),
            MagicMock(),
        )
        diode.GetReference.return_value, diode.GetValue.return_value = "D5", "ESD"
        efuse.GetReference.return_value, efuse.GetValue.return_value = (
            "U1",
            "INPUT EFUSE",
        )
        supervisor.GetReference.return_value, supervisor.GetValue.return_value = (
            "U29",
            "TPS3702",
        )
        supervisor.GetFieldsText.return_value = {"Description": "Host VBUS monitor"}
        ordinary.GetReference.return_value, ordinary.GetValue.return_value = (
            "U2",
            "LOGIC DRIVER",
        )
        for part, net in (
            (diode, "CAM3_OPTOIN"),
            (efuse, "EFUSE_OVLO"),
            (supervisor, "USB_HOST_OE_N"),
            (ordinary, "OTHER"),
        ):
            pad = MagicMock()
            pad.GetNetname.return_value = net
            part.Pads.return_value = [pad]
        board.GetFootprints.return_value = [diode, efuse, supervisor, ordinary]
        board.GetNetsByName.return_value = {
            "BTS_R_EN": 1,
            "FRONT_PWM_IN": 2,
            "LIMIT_MCU_INV": 3,
            "ORDINARY_SIGNAL": 4,
            "TOP_CURRENT_RAW": 5,
        }
        self.assertEqual(
            protection_nets(board),
            {
                "CAM3_OPTOIN",
                "EFUSE_OVLO",
                "USB_HOST_OE_N",
                "BTS_R_EN",
                "FRONT_PWM_IN",
                "LIMIT_MCU_INV",
                "TOP_CURRENT_RAW",
            },
        )


if __name__ == "__main__":
    unittest.main()

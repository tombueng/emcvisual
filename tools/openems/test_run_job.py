#!/usr/bin/env python3
"""Checks for run_job.py, no openEMS run needed (the imports still need the venv):

    tools/openems/.venv/bin/python tools/openems/test_run_job.py
"""
import os
import sys
import tempfile
import unittest

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import run_job as rj  # noqa: E402

RES = 0.8


def job_with(barrels, caps=(), ports=()):
    """A two-layer board 20 x 10 mm with the given vias, capacitors and ports."""
    job = {
        'mesh': {'res': RES, 'maxRes': 4, 'airXY': 20, 'airAbove': 25, 'airBelow': 20},
        'outline': [[0, 0], [20, 0], [20, 10], [0, 10]],
        'layers': [{'z': 0}, {'z': -1.6}],
        'grid': {'x0': 0, 'nx': 21, 'dx': 1, 'y0': 0.5, 'ny': 3, 'dy': 1, 'z0': -10, 'nz': 11, 'dz': 1},
        'barrels': [{'x': x, 'y': y, 'z0': -1.6, 'z1': 0, 'net': 1, 'r': 0.3, 'isolate': [1]} for x, y in barrels],
        'caps': [{'start': list(a), 'stop': list(b), 'dir': 0} for a, b in caps],
    }
    src = {'ports': [{'start': list(a), 'stop': list(b), 'dir': 2} for a, b in ports], 'lumped': [], 'shorts': []}
    return job, src


def min_gap(lines):
    return float(np.min(np.diff(np.sort(lines))))


class MeshLines(unittest.TestCase):
    def test_vias_a_fraction_of_a_micrometre_apart_share_a_line(self):
        # from issue #2: via pairs 0.2 µm apart in x and 0.6 µm apart in y
        job, src = job_with([(7.18, 3.0), (7.1802, 6.0), (12.0, 4.5), (15.0, 4.5006)])
        X, Y, _ = rj.mesh_lines(job, src, RES)
        self.assertGreaterEqual(min_gap(X), RES / 3 - 1e-9)
        self.assertGreaterEqual(min_gap(Y), RES / 3 - 1e-9)
        self.assertIn(7.18, np.round(X, 4))

    def test_vias_far_enough_apart_keep_their_own_lines(self):
        job, src = job_with([(5.0, 5.0), (6.0, 5.0)])
        X, _, _ = rj.mesh_lines(job, src, RES)
        self.assertIn(5.0, np.round(X, 4))
        self.assertIn(6.0, np.round(X, 4))

    def test_element_ends_a_few_micrometres_apart_share_a_line(self):
        # a port beside a capacitor whose pad is 0.3 µm further right
        job, src = job_with([], caps=[((9.0003, 2.0, 0), (10.0, 2.0, 0))], ports=[((9.0, 5.0, 0), (9.0, 5.0, -1.6))])
        X, _, _ = rj.mesh_lines(job, src, RES)
        self.assertGreaterEqual(min_gap(X), RES / 16 - 1e-9)
        snap = rj.element_snap(job, src, RES)
        # the elements sit on the lines the mesh has
        for e in src['ports'] + job['caps']:
            for p in (e['start'], e['stop']):
                self.assertIn(snap(p)[0], np.round(X, 4))
        self.assertEqual(snap(job['caps'][0]['start'])[0], snap(src['ports'][0]['start'])[0])
        # the capacitor keeps its length
        self.assertEqual(snap(job['caps'][0]['stop'])[0], 10.0)

    def test_element_ends_stay_put_without_a_close_neighbour(self):
        job, src = job_with([], caps=[((3.0, 2.0, 0), (4.0, 2.0, 0))], ports=[((9.0, 5.0, 0), (9.0, 5.0, -1.6))])
        snap = rj.element_snap(job, src, RES)
        self.assertEqual(snap([3.0, 2.0, 0]), [3.0, 2.0, 0])
        self.assertEqual(snap([9.0, 5.0, -1.6]), [9.0, 5.0, -1.6])

    def test_a_cluster_never_spans_the_tolerance(self):
        # a chain of ends 0.03 mm apart: anchored on the first, not chained through
        m = rj.snap_map([1.0, 1.03, 1.06, 1.09], 0.05)
        self.assertEqual(m, {1.0: 1.0, 1.03: 1.0, 1.06: 1.06, 1.09: 1.06})


class CapacitorModel(unittest.TestCase):
    def test_a_big_capacitor_is_its_series_resistance(self):
        self.assertEqual(rj.cap_element({'c': 22e-6}, 20e6, 'auto'), {'R': 0.02})
        self.assertEqual(rj.cap_element({'c': 100e-9, 'esr': 0.1}, 20e6, 'auto'), {'R': 0.1})
        self.assertEqual(rj.cap_element({'c': 10e-9}, 20e6, 'auto'), {'R': 0.02})   # 0.8 Ω at 20 MHz

    def test_a_small_capacitor_stays_a_capacitor(self):
        self.assertEqual(rj.cap_element({'c': 1e-9}, 20e6, 'auto'), {'C': 1e-9, 'R': 10e3})   # 8 Ω
        self.assertEqual(rj.cap_element({'c': 100e-12}, 20e6, 'auto'), {'C': 100e-12, 'R': 10e3})

    def test_esr_mode_makes_every_capacitor_a_resistance(self):
        self.assertEqual(rj.cap_element({'c': 100e-12}, 20e6, 'esr'), {'R': 0.02})

    def test_never_a_series_element(self):
        for c in (10e-12, 1e-9, 1e-6):
            for mode in ('auto', 'esr'):
                el = rj.cap_element({'c': c, 'esl': 1e-9}, 20e6, mode)
                self.assertNotIn('L', el)
                self.assertNotIn('LEtype', el)


class RunState(unittest.TestCase):
    STEPS = list(range(1000, 101000, 1000))

    def test_a_decaying_run_has_no_rise(self):
        energy = [1e-15 * 0.93 ** i for i in range(100)]
        self.assertLess(rj.energy_rise_db(self.STEPS, energy, 5000), 1)

    def test_a_swinging_but_stable_run_has_no_rise(self):
        energy = [1e-17 * (3 if i % 4 == 0 else 1) for i in range(100)]
        self.assertLess(rj.energy_rise_db(self.STEPS, energy, 5000), rj.RISE_UNSTABLE_DB)

    def test_growth_after_the_lowest_point_is_found(self):
        energy = [1e-15 * (0.9 ** i if i < 50 else 0.9 ** 50 * 1.15 ** (i - 50)) for i in range(100)]
        self.assertGreater(rj.energy_rise_db(self.STEPS, energy, 5000), rj.RISE_UNSTABLE_DB)

    def test_the_rise_of_the_pulse_itself_does_not_count(self):
        energy = [1e-27, 1e-22, 1e-18] + [1e-15 * 0.93 ** i for i in range(97)]
        self.assertLess(rj.energy_rise_db(self.STEPS, energy, 5000), 1)

    def test_too_few_samples_give_no_verdict(self):
        self.assertEqual(rj.energy_rise_db([1000, 2000], [1e-20, 1e-12], 5000), 0.0)

    def test_the_files_openems_writes(self):
        with tempfile.TemporaryDirectory(dir=os.path.dirname(os.path.abspath(__file__))) as d:
            with open(os.path.join(d, 'openEMS_stats.txt'), 'w') as f:
                f.write('1000\t% number of cells\n2e-13\t% timestep (s)\n100000\t% number of iterations\n')
            with open(os.path.join(d, 'openEMS_run_stats.txt'), 'w') as f:
                f.write('%time\ttimestep\tspeed\tenergy\n')
                for i, n in enumerate(self.STEPS):
                    f.write(f'{i}\t{n}\t1e7\t{1e-15 * 0.93 ** i}\n')
            state = rj.run_state(d, 100000, 1e-9)
        self.assertEqual((state['steps'], state['converged']), (100000, False))
        self.assertLess(state['energyRiseDb'], 1)
        self.assertIn('step limit', rj.run_warning(state, -30))
        self.assertIn('unstable', rj.run_warning({**state, 'energyRiseDb': 20.0}, -30))
        self.assertIsNone(rj.run_warning({**state, 'converged': True}, -30))


if __name__ == '__main__':
    unittest.main()

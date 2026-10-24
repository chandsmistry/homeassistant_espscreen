"""The plant room card's derived states (screen_manager/app/plant_room.py)."""
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'screen_manager/app'))
import plant_room as pr  # noqa: E402

NOW = 1_800_000_000.0


def st(value, unit=None, **attrs):
    a = dict(attrs)
    if unit:
        a['unit_of_measurement'] = unit
    return {'state': str(value), 'attributes': a, 'last_updated': '2027-01-15T08:00:00+00:00'}


def base():
    P = pr.PRESET
    return {
        P['signal']: st('on'), P['running']: st('on'), P['trouble']: st('off'),
        P['gas']: st(0, 'kW'), P['pump']: st('off'), P['primary_flow']: st(0),
        P['thermostat']: st('heat', hvac_action='idle', preset_mode='none'),
        P['hot_water']: st('off', hot_water_schedule_active=False, boiler_active=False,
                           operation_mode='off', operation_list=['off', 'schedule', 'boost_30m', 'boost_1h', 'boost_2h']),
        P['flow_temp']: st(45), P['return_temp']: st(40), P['pressure']: st(1.5),
        P['cylinder']: st(55), P['mains_flow']: st(0, 'ml/s'), P['hot_draw']: st('off'),
        P['salt_low']: st('off'), P['salt_low_2']: st('off'), P['salt_days']: st(22),
        P['salt_replaced']: st('2026-10-24T13:31:34.909153+00:00'),
    }


class Rules(unittest.TestCase):
    def test_offline_needs_signal_and_running(self):
        s = base(); s[pr.PRESET['running']] = st('off')
        self.assertEqual(pr.facts(s, now=NOW)['boiler'], pr.BOILER_OFFLINE)

    def test_standby_firing_fault(self):
        s = base()
        self.assertEqual(pr.facts(s, now=NOW)['boiler'], pr.BOILER_STANDBY)
        s[pr.PRESET['gas']] = st(0.5, 'kW')
        self.assertEqual(pr.facts(s, now=NOW)['boiler'], pr.BOILER_STANDBY)  # not above 0.5
        s[pr.PRESET['gas']] = st(4.2, 'kW')
        self.assertEqual(pr.facts(s, now=NOW)['boiler'], pr.BOILER_FIRING)
        s[pr.PRESET['trouble']] = st('on')
        self.assertEqual(pr.facts(s, now=NOW)['boiler'], pr.BOILER_FAULT)

    def test_calls_and_valves(self):
        s = base()
        f = pr.facts(s, now=NOW)
        self.assertFalse(f['heat_call'] or f['dhw_call'])
        s[pr.PRESET['thermostat']] = st('heat', hvac_action='heating')
        self.assertTrue(pr.facts(s, now=NOW)['zv1'])
        s[pr.PRESET['pump']] = st('running')
        s[pr.PRESET['hot_water']] = st('schedule', hot_water_schedule_active=True, boiler_active=True,
                                           operation_mode='schedule', operation_list=['off', 'schedule'])
        f = pr.facts(s, now=NOW)
        self.assertTrue(f['dhw_call'] and f['zv2'])
        s[pr.PRESET['pump']] = st('off'); s[pr.PRESET['primary_flow']] = st(0)
        self.assertTrue(pr.facts(s, now=NOW)['dhw_call'])  # the confirmed call can precede circulation

    def test_pump_overrun_and_hwc_are_active(self):
        for state in ('overrun', 'hwc'):
            s = base(); s[pr.PRESET['pump']] = st(state)
            self.assertTrue(pr.facts(s, now=NOW)['active'])

    def test_mains_units(self):
        self.assertAlmostEqual(pr.mains_lpm(st(25, 'ml/s')), 1.5)
        self.assertAlmostEqual(pr.mains_lpm(st(0.05, 'L/s')), 3.0)
        self.assertAlmostEqual(pr.mains_lpm(st(2, 'L/min')), 2.0)
        s = base(); s[pr.PRESET['mains_flow']] = st(12.5, 'ml/s')  # 0.75 L/min
        self.assertTrue(pr.facts(s, now=NOW)['mains_active'])

    def test_pressure_and_condensing(self):
        s = base()
        for value, ok in ((0.9, False), (1.0, True), (2.7, True), (2.8, False)):
            s[pr.PRESET['pressure']] = st(value)
            self.assertEqual(pr.facts(s, now=NOW)['pressure_ok'], ok)
        s[pr.PRESET['return_temp']] = st(54)
        self.assertFalse(pr.facts(s, now=NOW)['condensing'])

    def test_stale(self):
        s = base()
        s[pr.PRESET['megaflo_intake']] = {'state': '40', 'attributes': {}, 'last_updated': '2027-01-15T07:00:00+00:00'}
        old = 1_800_000_000.0
        from datetime import datetime
        moment = datetime.fromisoformat('2027-01-15T07:00:00+00:00').timestamp()
        self.assertFalse(pr.facts(s, now=moment + 7200)['stale_intake'])
        self.assertTrue(pr.facts(s, now=moment + 7201)['stale_intake'])

    def test_probe_colours(self):
        self.assertEqual(pr.probe(None), pr.IDLE)
        self.assertEqual(pr.probe(0.5), pr.IDLE)
        self.assertEqual(pr.probe(101), pr.IDLE)
        self.assertEqual(pr.probe(29), pr.COLD)
        self.assertEqual(pr.probe(30), pr.HOT)
        self.assertEqual(pr.probe(49), pr.HOT)
        self.assertEqual(pr.probe(50), pr.HEAT)
        self.assertEqual(pr.probe(41, True), pr.HOT)
        self.assertEqual(pr.probe(42, True), pr.HEAT)

    def test_immersion(self):
        s = base()
        s[pr.PRESET['immersion_power']] = st(150, 'W')
        self.assertTrue(pr.facts(s, now=NOW)['immersion_heating'])
        s[pr.PRESET['immersion_power']] = st(100, 'W')
        self.assertFalse(pr.facts(s, now=NOW)['immersion_heating'])
        s[pr.PRESET['immersion']] = st('on')
        f = pr.facts(s, now=NOW)
        self.assertFalse(f['immersion_heating'])  # switch-only is not measured heat
        self.assertTrue(f['immersion_active'])
        hot = pr.payload(s, now=NOW)['tabs'][1]
        self.assertEqual(hot['h'], 'Immersion on')
        self.assertEqual(hot['r'][3][1:3], ['On', pr.IDLE])

    def test_salt_physical_alarms_override_countdown(self):
        s = base()
        f = pr.facts(s, now=NOW)
        self.assertTrue(f['salt_known'])
        self.assertFalse(f['salt_low'] or f['salt_empty'])
        self.assertEqual(f['salt_days'], 22)
        s[pr.PRESET['salt_low']] = st('on')
        f = pr.facts(s, now=NOW)
        self.assertTrue(f['salt_low'])
        self.assertFalse(f['salt_empty'])
        s[pr.PRESET['salt_low_2']] = st('on')
        f = pr.facts(s, now=NOW)
        self.assertTrue(f['salt_empty'])
        s[pr.PRESET['salt_low']] = st('unavailable')
        self.assertFalse(pr.facts(s, now=NOW)['salt_known'])

    def test_hot_water_call_uses_selected_mode_and_boiler(self):
        s = base(); s[pr.PRESET['pump']] = st('running')
        common = {'operation_list': ['off', 'schedule', 'boost_30m', 'boost_1h', 'boost_2h']}
        s[pr.PRESET['hot_water']] = st('boost_1h', operation_mode='boost_1h', boiler_active=True,
                                           hot_water_schedule_active=False, **common)
        self.assertTrue(pr.facts(s, now=NOW)['dhw_call'])
        s[pr.PRESET['hot_water']]['attributes']['boiler_active'] = False
        self.assertFalse(pr.facts(s, now=NOW)['dhw_call'])

    def test_absolute_countdown(self):
        from datetime import datetime, timezone
        now = datetime(2027, 1, 15, 12, 0, tzinfo=timezone.utc).timestamp()
        self.assertEqual(pr._countdown('2027-01-15T13:02:01+00:00', now), '1h 3m')
        self.assertEqual(pr._countdown('2027-01-15T12:00:30+00:00', now), '<1m')
        self.assertEqual(pr._countdown('2027-01-15T11:59:59+00:00', now), '')

    def test_thermocline(self):
        s = base()
        self.assertEqual(pr.thermocline(pr.facts(s, now=NOW)), round(8 + 35 / 40 * 84))
        s[pr.PRESET['cylinder']] = st(10)
        self.assertEqual(pr.thermocline(pr.facts(s, now=NOW)), 8)
        s[pr.PRESET['cylinder']] = st(90)
        self.assertEqual(pr.thermocline(pr.facts(s, now=NOW)), 92)
        s[pr.PRESET['mains_flow']] = st(2, 'L/min')
        self.assertEqual(pr.thermocline(pr.facts(s, now=NOW)), 72)  # cold draw lifts the cold region by 20


class Payload(unittest.TestCase):
    def test_shape_with_nothing(self):
        x = pr.payload({}, now=NOW)
        self.assertEqual(x['b'][0], pr.BOILER_OFFLINE)
        self.assertEqual([t['k'] for t in x['tabs']], ['heat', 'hot', 'cold'])
        self.assertEqual(x['tabs'][0]['r'][0][1], '–')
        self.assertEqual(x['a']['c'], [])

    def test_actions_and_entities(self):
        x = pr.payload(base(), now=NOW)
        self.assertEqual(x['a']['e'], 'climate.hallway_thermostat')
        self.assertEqual([c[3] for c in x['a']['c']], ['off', 'heat', 'none', 'eco'])
        self.assertEqual([c[4] for c in x['a']['c']], [False, True, True, False])
        self.assertEqual(x['a']['c'][0][:3], ['Radiators off', 'climate.set_hvac_mode', 'hvac_mode'])
        # Only these two services ever leave the card.
        self.assertEqual({c[1] for c in x['a']['c']}, {'climate.set_hvac_mode', 'climate.set_preset_mode'})
        s = base(); s[pr.PRESET['thermostat']] = st('heat_cool', hvac_action='idle', preset_mode='away')
        self.assertEqual(pr.payload(s, now=NOW)['a']['c'], [])
        # The schematic finds its sensors by the rows' places.
        rows = lambda tab: [r[3] for r in x['tabs'][tab]['r']]
        P = pr.PRESET
        self.assertEqual((rows(0)[0], rows(0)[2], rows(0)[3], rows(0)[6]), (P['flow_temp'], P['return_temp'], P['pressure'], P['house_temp']))
        self.assertEqual((rows(1)[0], rows(2)[0]), (P['cylinder'], P['mains_flow']))
        self.assertEqual(x['tabs'][0]['r'][0][3], pr.PRESET['flow_temp'])

    def test_mapping_overrides_one_role(self):
        m = pr.clean_mapping({'flow_temp': 'sensor.other', 'gas': pr.PRESET['gas'], 'bogus': 'sensor.x'})
        self.assertEqual(m, {'flow_temp': 'sensor.other'})
        self.assertIn('sensor.other', pr.mapped_entities(m))
        self.assertNotIn(pr.PRESET['flow_temp'], pr.mapped_entities(m))
        self.assertIsNone(pr.clean_mapping({'gas': 'not an entity'}))
        self.assertIsNone(pr.clean_mapping([]))
        self.assertEqual(pr.clean_mapping(None), {})

    def test_wire_is_small(self):
        import json
        self.assertLess(len(json.dumps(pr.payload(base(), now=NOW), separators=(",", ":"), ensure_ascii=False).encode()), 3600)

    def test_cylinder_top_bulk_and_stale_rows(self):
        s = base()
        s[pr.PRESET['cylinder']] = st(38.1, usable_hot_water_temperature_c=39.3,
                                      usable_hot_water_age_minutes=2,
                                      usable_hot_water_confidence='Recent observation')
        sc = pr.scene(s, now=NOW)
        self.assertEqual(sc['x'][pr.T_CYL][0], '39.3 °C')
        self.assertEqual(sc['x'][pr.T_CYL_TAG][0], 'TOP EST')
        self.assertEqual(sc['x'][pr.T_CYL_SUB][0], 'BULK|38.1 °C')
        s[pr.PRESET['cylinder']]['attributes']['usable_hot_water_age_minutes'] = 181
        sc = pr.scene(s, now=NOW)
        self.assertEqual(sc['x'][pr.T_CYL][0], '38.1 °C')
        self.assertEqual(sc['x'][pr.T_CYL_SUB][0], 'OLD EST.|39.3°')
        s[pr.PRESET['cylinder']]['attributes'] = {}
        self.assertEqual(pr.scene(s, now=NOW)['x'][pr.T_CYL_SUB][0], 'TOP|NOT OBSERVED')

    def test_appended_wire_slot_keeps_old_firmware_indices(self):
        self.assertEqual((pr.T_CIRCUIT, pr.T_MANAGER, pr.T_IMM_STATE, pr.T_SALT), (21, 22, 23, 32))
        self.assertEqual((pr.T_CYL_SUB, pr.T_SALT_DAYS, pr.T_COUNT), (33, 34, 35))
        sc = pr.scene(base(), now=NOW)
        self.assertEqual(len(sc['x']), pr.T_COUNT)
        self.assertEqual(sc['x'][pr.T_CIRCUIT][0], 'n/a')
        self.assertEqual(sc['x'][pr.T_CYL_SUB][0], 'TOP|NOT OBSERVED')

    def test_kinetico_scene_states_and_guard_target(self):
        s = base()
        sc = pr.scene(s, now=NOW)
        self.assertEqual(sc['x'][pr.T_SALT_DAYS][0], '22 days left')
        self.assertEqual(sc['x'][pr.T_SALT][0], 'Salt level OK')
        self.assertEqual(sc['e'][-4:], [pr.PRESET['salt_low'], pr.PRESET['salt_low_2'], pr.PRESET['salt_replaced'],
                                        pr.PRESET['salt_due']])
        s[pr.PRESET['salt_low']] = st('on')
        self.assertEqual(pr.scene(s, now=NOW)['x'][pr.T_SALT][0], 'Salt low · top up')
        s[pr.PRESET['salt_low_2']] = st('on')
        empty = pr.scene(s, now=NOW)
        self.assertEqual(empty['x'][pr.T_SALT][0], 'Salt empty · replace')
        self.assertTrue(empty['f'] & (1 << pr.F_SALT_EMPTY))
        s[pr.PRESET['salt_low']] = st('unknown')
        unknown = pr.scene(s, now=NOW)
        self.assertEqual(unknown['x'][pr.T_SALT][0], 'Salt low · top up')
        self.assertTrue(unknown['f'] & (1 << pr.F_SALT_UNKNOWN))

    def test_radiator_uses_deployed_piecewise_rgb(self):
        s = base()
        s[pr.PRESET['house_temp']] = st(21.9)
        self.assertEqual(pr.scene(s, now=NOW)['rh'], 0xe8812f)
        s[pr.PRESET['house_temp']] = st(26)
        self.assertEqual(pr.scene(s, now=NOW)['rh'], 0xe76435)

    def test_countdown_and_switch_only_immersion(self):
        from datetime import datetime, timezone
        now = datetime(2027, 1, 15, 12, 0, tzinfo=timezone.utc).timestamp()
        s = base(); s[pr.PRESET['pump']] = st('running')
        s[pr.PRESET['hot_water']] = st('boost_2h', operation_mode='boost_2h', boiler_active=True,
                                           hot_water_schedule_active=False, boost_timer_end='2027-01-15T13:02:01+00:00',
                                           operation_list=['off', 'boost_2h'])
        s[pr.PRESET['immersion']] = st('on'); s[pr.PRESET['immersion_power']] = st(0, 'W')
        sc = pr.scene(s, now=now)
        self.assertEqual(sc['x'][pr.T_HOT][0], 'Calling · 1h 3m')
        self.assertFalse(sc['f'] & (1 << pr.F_IMMERSION))
        self.assertEqual(sc['x'][pr.T_IMM_STATE], ['Active', pr.S_DIM])


class Layout(unittest.TestCase):
    def test_tile_in_a_layout(self):
        import core
        make = lambda options: core.validate_layout({'title': 'Plant', 'tiles': [
            {'entity': 'screen.plant_room', 'name': '', 'options': {'size': 'square', 'display': 'standard', **options}}]})
        layout = make({'plant_room': {'flow_temp': 'sensor.other', 'gas': pr.PRESET['gas']}})
        self.assertEqual(layout['tiles'][0]['options'], {'size': 'square', 'plant_room': {'flow_temp': 'sensor.other'}})
        self.assertEqual(core.min_firmware(layout), core.PLANT_ROOM_MIN_FIRMWARE)
        self.assertEqual(core.builtin_name('screen.plant_room', core.english), 'Plant room')
        with self.assertRaises(ValueError):
            make({'plant_room': {'gas': 'not an entity'}})
        other = core.validate_layout({'title': 'x', 'tiles': [{'entity': 'screen.clock', 'name': '', 'options': {'size': 'square', 'plant_room': {}}}]})
        self.assertNotIn('plant_room', other['tiles'][0]['options'])

    def test_message_carries_the_plant_room(self):
        import core
        tile = {'entity': 'screen.plant_room', 'name': '', 'options': {'size': 'square'}}
        message = core.state_message(0, tile, base(), core.extras(tile, base()))
        self.assertEqual(message['x']['b'][0], pr.BOILER_STANDBY)
        self.assertEqual(message['name'], 'Plant room')


if __name__ == '__main__':
    unittest.main()


class PlantRoomPageDocument(unittest.TestCase):
    def test_library_builtin_accepted(self):
        import page_layout
        self.assertEqual(page_layout._entity({'kind': 'builtin', 'name': 'plant_room'}, [], None), 'screen.plant_room')

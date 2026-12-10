import unittest
from datetime import date, datetime, timedelta
from .forecast import JST, hours, make_payload, merge_payloads
from .wind_periods import WindPeriod, overlay_winds

DAY = date(2026,12,11)
RUN = datetime(2026,12,10,12,tzinfo=JST)
H = hours(DAY)
SAMPLE = dict(u=0,v=-3,temp_k=287.15,mslp_pa=102506)


class WindPeriodsTest(unittest.TestCase):
    def test_containing_period_at_exact_boundary(self):
        msm = make_payload(DAY,RUN,{('RJFU',t):SAMPLE for t in H[:7]})
        p = WindPeriod('RJFU',RUN,H[0],H[3],320,13)
        q = WindPeriod('RJFU',RUN,H[3],H[6],140,12)
        got = overlay_winds(msm,[p,q])['forecasts']
        self.assertEqual([c['wind'] for c in got],
                         ['33013']*3+['15012']*3+['01006'])
        self.assertEqual([c['rwy'] for c in got[:6]],['32']*3+['14']*3)
        self.assertTrue(all((c['temp'],c['qnh'])==(14,'3027') for c in got))
        self.assertEqual(got[6],msm['forecasts'][6])

    def test_newer_bulletin_overrides_only_covered_hours(self):
        msm = make_payload(DAY,RUN,{('RJFU',H[0]):SAMPLE,('RJFM',H[0]):SAMPLE})
        p = WindPeriod('RJFU',RUN,H[0],H[3],320,13)
        q = WindPeriod('RJFU',RUN+timedelta(hours=6),H[0],H[1],140,2)
        got = {c['airport']:c for c in overlay_winds(msm,[q,p])['forecasts']}
        self.assertEqual(got['RJFU']['wind'],'15002')
        self.assertEqual(got['RJFM']['wind'],'01006')

    def test_independent_msm_runs_and_partial_coverage(self):
        older = make_payload(DAY,RUN,{('RJFU',H[0]):SAMPLE})
        newer = make_payload(DAY,RUN+timedelta(hours=3),{('RJFU',H[1]):SAMPLE})
        p = WindPeriod('RJFU',RUN,H[0],H[3],320,0)
        got = overlay_winds(merge_payloads(DAY,older,newer),[p])['forecasts']
        self.assertEqual(len(got),2)
        self.assertEqual(len({c['model_run_utc'] for c in got}),2)
        self.assertEqual([(c['wind'],c['rwy']) for c in got],[('00000','32')]*2)

    def test_conflicting_ranges_fail_instead_of_choosing_arbitrarily(self):
        msm = make_payload(DAY,RUN,{('RJFU',H[1]):SAMPLE})
        p = WindPeriod('RJFU',RUN,H[0],H[3],320,13)
        q = WindPeriod('RJFU',RUN,H[1],H[4],140,12)
        with self.assertRaisesRegex(ValueError,'overlapping'):
            overlay_winds(msm,[p,q])

    def test_magnetic_direction_quantized_to_tens_across_north(self):
        msm = make_payload(DAY,RUN,{('RJFU',t):SAMPLE for t in H[0:3]})
        periods = [WindPeriod('RJFU',RUN,H[i],H[i+1],true,13)
                   for i,true in enumerate([349,356,314])]
        got = overlay_winds(msm,periods)['forecasts']
        self.assertEqual([c['wind'] for c in got],['36013','01013','32013'])

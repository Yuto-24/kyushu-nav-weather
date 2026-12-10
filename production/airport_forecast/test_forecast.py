import unittest
from datetime import date, datetime, timedelta
from .forecast import AIRPORTS, JST, UTC, encode_cell, hours, make_payload, merge_payloads, surface_urls
D = date(2026,12,11)
RUN = datetime(2026,12,10,12,tzinfo=JST)
class ForecastTest(unittest.TestCase):
 def test_prev_day_runs(self):
  self.assertTrue(surface_urls(RUN,D)[0].endswith('FH16-33_grib2.bin'))
  self.assertEqual(len(surface_urls(RUN+timedelta(hours=6),D)),2)
  self.assertTrue(surface_urls(datetime(2026,12,11,12,tzinfo=JST),D))
 def test_complete(self):
  src={(a,t):dict(u=0,v=0,temp_k=287.15,mslp_pa=102506) for a in AIRPORTS for t in hours(D)}
  rows=make_payload(D,RUN,src)['forecasts']
  self.assertEqual(len(rows),63)
  self.assertEqual([(r['airport'],r['rwy']) for r in rows[::9]], [(a,c[2]) for a,c in AIRPORTS.items()])
  self.assertEqual((rows[0]['wind'],rows[0]['temp'],rows[0]['qnh']),('00000',14,'3027'))
  del src[next(iter(src))]
  self.assertEqual(len(make_payload(D,RUN,src)["forecasts"]),62)
  self.assertEqual(make_payload(D,RUN,{})["forecasts"],[])
 def test_mixed_runs(self):
  t=hours(D)[0];h=hours(D)[1]
  r=dict(u=0,v=0,temp_k=287.15,mslp_pa=102506)
  older=make_payload(D,RUN,{('RJFU',t):r,('RJFM',h):r})
  newer=make_payload(D,RUN+timedelta(hours=3),{('RJFU',t):dict(r,temp_k=288.15)})
  cells=merge_payloads(D,newer,older)["forecasts"]
  self.assertEqual({c['airport']:c['temp'] for c in cells},{'RJFU':15,'RJFM':14})
  self.assertEqual(len({c['model_run_utc'] for c in cells}),2)
 def test_strong_wind_overrides_default(self):
  t=hours(D)[0]
  self.assertEqual(encode_cell('RJFO',t,u=0,v=5,temp_k=272,mslp_pa=101325)['rwy'],'19')
  r=encode_cell('RJFO',t,u=0,v=-5,temp_k=272,mslp_pa=101325)
  self.assertEqual((r['rwy'],r['wind'],r['temp']),('01','01010',-1))
if __name__ == '__main__': unittest.main()

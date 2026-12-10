import unittest
import numpy as np
from .test_forecast import RUN,D
from .surface import POINTS, forecast_from_records, sample_grid
from .forecast import hours
class Rec:
 def __init__(self,when,cut):
  self.discipline=0
  self.parameterCategory,self.parameterNumber,self.typeOfLevel,self.level,self.units,self.val=cut
  self.validDate=when
  self.analDate=RUN
 def valid_key(self,key): return False
 def latlons(self): return np.meshgrid([36,28],[128,134],indexing='ij')
 @property
 def values(self): return np.full((2,2),self.val,dtype=float)
class SurfaceTest(unittest.TestCase):
 def test_bilinear(self):
  y,x=np.meshgrid([3,1],[2,4],indexing='ij')
  self.assertAlmostEqual(sample_grid(y,x,y+x,{'p':(2,2.6)})['p'],4.6)
  with self.assertRaises(ValueError): sample_grid(y,x,y+x,{'p':(0,1)})
 def test_extract(self):
  fs=[(3,1,'meanSea',0,'Pa',102506),(0,0,'heightAboveGround',1.5,'K',287.15),
      (2,2,'heightAboveGround',10,'m s**-1',0),(2,3,'heightAboveGround',10,'m s**-1',0)]
  records=[Rec(t,x) for t in hours(D) for x in fs]
  payload=forecast_from_records(records,RUN,D)
  self.assertEqual(len(payload['forecasts']),63);self.assertEqual(payload['forecasts'][0]['qnh'],'3027')
  self.assertEqual(len(forecast_from_records(records[:-1],RUN,D)["forecasts"]),56)
  with self.assertRaises(ValueError): forecast_from_records(records+[records[0]],RUN,D)
if __name__=='__main__':unittest.main()

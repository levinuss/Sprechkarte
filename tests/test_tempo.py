import subprocess, sys, tempfile, unittest, wave
from pathlib import Path
import numpy as np
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'sprechkarte'))
from tempo import arguments

class Tempo(unittest.TestCase):
    def test_pitch(self):
        sr=24000
        with tempfile.TemporaryDirectory() as tmp:
            src,dst=Path(tmp)/'input.wav',Path(tmp)/'output.wav'
            with wave.open(str(src),'wb') as f:
                f.setparams((1,2,sr,0,'NONE',''))
                f.writeframes((15000*np.sin(2*np.pi*440*np.arange(4*sr)/sr)).astype('<i2').tobytes())
            for rate in (.5,.8,1.3,1.5,2):
                subprocess.run(['ffmpeg',*arguments(src,dst,rate)],check=True)
                with wave.open(str(dst)) as f:
                    data=np.frombuffer(f.readframes(f.getnframes()),dtype='<i2')
                hz=np.argmax(abs(np.fft.rfft(data)))*sr/len(data)
                print(rate,round(hz,2),round(len(data)/sr,3))
                self.assertAlmostEqual(hz,440,delta=1)
                self.assertAlmostEqual(len(data)/sr,4/rate,delta=.05)

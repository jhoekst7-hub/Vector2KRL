"""Synthetic geometry tests; no robot/controller or full-app claim."""
import numpy as np
from shape_noise import reconstruct,curvature_variation

def main():
    x=np.linspace(0,10,501)
    line=list(zip(x,.015*np.sin(x*30)))
    line[0]=(0,0);line[-1]=(10,0)
    cleaned=reconstruct(line,[],.025,.4)
    assert cleaned==[(0.,0.),(10.,0.)]
    t=np.linspace(0,np.pi,601)
    radius=5+.02*np.sin(40*t)
    noisy=np.column_stack([radius*np.cos(t),radius*np.sin(t)])
    cleaned=np.array(reconstruct(noisy.tolist(),[],.025,.4))
    assert np.array_equal(cleaned[0],noisy[0]) and np.array_equal(cleaned[-1],noisy[-1])
    assert curvature_variation(cleaned)<curvature_variation(noisy)
    # Original-to-cleaned sampled nearest-segment distance, independent test.
    def distance(a,b):
        st=b[:-1];v=b[1:]-st;den=np.maximum(np.sum(v*v,axis=1),1e-24)
        worst=0
        for p in a:
            u=np.clip(np.sum((p-st)*v,axis=1)/den,0,1)
            worst=max(worst,float(np.min(np.linalg.norm(p-st-u[:,None]*v,axis=1))))
        return worst
    error=max(distance(noisy,cleaned),distance(cleaned,noisy))
    assert error<.03,error
    square=[(0,0),(10,0),(10,10),(0,10),(0,0)]
    q=reconstruct(square,[0,1,2,3],.025,.4)
    assert q==square
    assert reconstruct(line,[],0,.4)==line
    print('PASS: noisy straight edge becomes one line; noisy curved edge has lower curvature variation')
    print('PASS: exact endpoints, locked square corners, closure and disabled mode')
    print('Synthetic curved-edge two-sided vertex/segment deviation mm:',round(error,6))

if __name__=='__main__':main()

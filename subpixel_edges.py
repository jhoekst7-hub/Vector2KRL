"""Linear RGB mixture projection for flat artwork; heuristic, not photo matting."""
import numpy as np

def coverage(rgb,foreground,background):
    rgb=np.asarray(rgb,float);f=np.asarray(foreground,float);b=np.asarray(background,float)
    direction=f-b;den=float(direction@direction)
    if den<1:raise ValueError('Foreground/background colors too similar')
    return np.clip(np.sum((rgb-b)*direction,axis=-1)/den,0,1)

def palette_coverage(rgb,alpha,centers,index,labels):
    """Recover coverage using the two colors supported by nearby source pixels.

    RGB distance alone can choose a third palette color at an antialiased
    interface (e.g. gray at a black/orange edge). That gives the two layers
    different boundaries and creates false fringes. Both sides must use the
    same locally supported pair.
    """
    from scipy.ndimage import uniform_filter
    rgb=np.asarray(rgb,float);centers=np.asarray(centers,float)
    if len(centers)==1:return np.asarray(alpha,float)/255
    best=np.zeros(labels.shape,dtype=np.int16)
    second=np.zeros_like(best)
    first_score=np.full(labels.shape,-1.0,dtype=np.float32)
    second_score=np.full_like(first_score,-1.0)
    for color_index in range(len(centers)):
        score=uniform_filter((labels==color_index).astype(np.float32),size=7)
        wins=score>first_score
        runner=(~wins)&(score>second_score)
        second[wins]=best[wins];second_score[wins]=first_score[wins]
        best[wins]=color_index;first_score[wins]=score[wins]
        second[runner]=color_index;second_score[runner]=score[runner]
    # Keep narrow, well-supported palette features even when a third color
    # occupies less of the neighborhood than the two surrounding regions.
    source_ids=np.clip(labels,0,len(centers)-1)
    strong=(labels>=0)&(np.sum((rgb-centers[source_ids])**2,axis=-1)<=15**2)
    promote=strong&(best!=source_ids)
    second[promote]=best[promote]
    best[promote]=source_ids[promote]
    second_score[promote]=first_score[promote]
    foreground=centers[best];background=centers[second]
    direction=foreground-background;den=np.sum(direction*direction,axis=-1)
    fraction=np.clip(np.sum((rgb-background)*direction,axis=-1)/np.maximum(den,1),0,1)
    amount=np.where(best==index,fraction,np.where(second==index,1-fraction,0))
    # Uniform-filter roundoff can leave a tiny positive score for an absent
    # neighbor. A locally solid region must stay solid rather than acquiring
    # holes from an arbitrary zero-support competing color.
    amount=np.where(second_score<1e-6,(best==index).astype(float),amount)
    return amount*np.asarray(alpha,float)/255

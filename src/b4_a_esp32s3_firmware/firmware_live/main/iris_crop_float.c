/* Board (ESP32-S3) build of the radial_refine_v2 iris detector in single precision.
 *
 * Generated from tools/iris_crop/iris_crop.c (the double-precision source that the PC
 * library iris_crop.dll is built from) by replacing double with float, the math calls with
 * their float versions and adding an f suffix to every floating constant. The algorithm,
 * thresholds and control flow are unchanged. The ESP32-S3 FPU executes float in hardware;
 * double is emulated in software, which made detection about 1.3 s per SHOT.
 * Results can differ from the double build in the last digits; see
 * tools/test_board_pipeline.py and reports/float_port_checks.json for the measured effect.
 * Compile with -Wdouble-promotion: no double arithmetic must remain. */
#include "iris_crop.h"
#include <math.h>
#include <string.h>
#define GRID 320
#define RAYS 72
/* Share of the iris extent (rx, ry along each axis) that may lie outside the image.
 * 0 keeps the original rule: the whole limbus ellipse must be inside. A larger value
 * accepts an iris that fills the view and is clipped at an edge; the unwrap marks the
 * missing samples invalid in its mask. Build-time only (e.g. -DIRIS_CROP_EDGE_SLACK=0.15). */
#ifndef IRIS_CROP_EDGE_SLACK
#define IRIS_CROP_EDGE_SLACK 0
#endif
#define EDGE_KEEP ((float)(1-(IRIS_CROP_EDGE_SLACK)))
#define PI 3.14159265f
typedef struct { uint32_t queue[GRID*GRID]; uint8_t seen[GRID*GRID]; } Scratch;
size_t iris_crop_workspace_bytes(void) { return sizeof(Scratch); }
static float sample(const uint8_t *g,int w,int h,int s,float x,float y) {
    int ix=(int)(x+0.5f), iy=(int)(y+0.5f);
    if(ix<0||iy<0||ix>=w||iy>=h) return -1;
    return g[(size_t)iy*s+ix];
}
/* Radial edge contrast: ignore saturated highlights and require valid samples. */
static float edge(const uint8_t *g,int w,int h,int s,float x,float y,
                   float dx,float dy,float r,float band) {
    float a=0,b=0;
    int k;
    /* Average along the tangent so a single eyelash/JPEG pixel cannot win. */
    for(k=-1;k<=1;k++) {
        float offset=k*fmaxf(1,band*.5f);
        float u=sample(g,w,h,s,x+dx*(r-band)-dy*offset,y+dy*(r-band)+dx*offset);
        float v=sample(g,w,h,s,x+dx*(r+band)-dy*offset,y+dy*(r+band)+dx*offset);
        if(u<0||v<0||u>245||v>245)return -255;
        a+=u;b+=v;
    }
    return (b-a)/3;
}
/* Locate the actual transition inside the broad contrast band. On a sharp
 * edge its maximum is a plateau; selecting the first point biases inward. */
static float refine_edge(const uint8_t *g,int w,int h,int s,float x,float y,
                          float dx,float dy,float radius,float band) {
    float r,best=6,first=0,last=0;
    for(r=fmaxf(1,radius-band);r<=radius+band;r+=.5f) {
        float v=edge(g,w,h,s,x,y,dx,dy,r,1);
        if(v>best+.01f){best=v;first=last=r;}
        else if(first&&fabsf(v-best)<=.01f&&r-last<.51f)last=r;
    }
    return first?(first+last)*.5f:radius;
}
static int solve(float a[3][4],float out[3]) {
    int i,j,k;
    for(i=0;i<3;i++) {
        int pivot=i;
        for(j=i+1;j<3;j++) if(fabsf(a[j][i])>fabsf(a[pivot][i])) pivot=j;
        if(fabsf(a[pivot][i])<1e-9f) return 0;
        for(k=i;k<4;k++) { float t=a[i][k];a[i][k]=a[pivot][k];a[pivot][k]=t; }
        { float d=a[i][i]; for(k=i;k<4;k++) a[i][k]/=d; }
        for(j=0;j<3;j++) if(j!=i) {
            float d=a[j][i]; for(k=i;k<4;k++) a[j][k]-=d*a[i][k];
        }
    }
    for(i=0;i<3;i++) out[i]=a[i][3];
    return 1;
}
int iris_crop_detect(const uint8_t *g,int w,int h,int stride,void *memory,
                     size_t bytes,IrisCrop *out) {
    Scratch *sc=(Scratch*)memory;
    int hist[256]={0},step,nw,nh,n,level,idx,thresholds[3],x,y;
    float best=-1,cx=0,cy=0,pr=0;
    if(!out) return -1;
    memset(out,0,sizeof(*out));
    if(!g||!sc||bytes<sizeof(*sc)||w<24||h<24||w>8192||h>8192||stride<w||
       (uintptr_t)sc % sizeof(uint32_t)) return -1;
    step=((w>h?w:h)+GRID-1)/GRID; nw=(w+step-1)/step; nh=(h+step-1)/step;n=nw*nh;
    for(y=0;y<nh;y++) for(x=0;x<nw;x++) hist[g[(size_t)y*step*stride+x*step]]++;
    for(level=0;level<3;level++) {
        int acc=0,t; for(t=0;t<255;t++) {acc+=hist[t];if(acc>=n/10000+1)break;}
        thresholds[level]=t+10+15*level;
    }
    for(level=0;level<3;level++) {
        int limit=thresholds[level];
        if(limit>120 || (level&&limit==thresholds[level-1])) continue;
        memset(sc->seen,0,(size_t)n);
        for(idx=0;idx<n;idx++) {
            int head=0,tail=0,minx=nw,miny=nh,maxx=0,maxy=0;
            float sx=0,sy=0,dark=0;
            if(sc->seen[idx])continue;
            sc->seen[idx]=1;x=idx%nw;y=idx/nw;
            if(g[(size_t)y*step*stride+x*step]>limit)continue;
            sc->queue[tail++]=(uint32_t)idx;
            while(head<tail) {
                int k=(int)sc->queue[head++],nb[4],j;
                x=k%nw;y=k/nw;sx+=x;sy+=y;dark+=g[(size_t)y*step*stride+x*step];
                if(x<minx)minx=x;if(x>maxx)maxx=x;if(y<miny)miny=y;if(y>maxy)maxy=y;
                nb[0]=x?k-1:-1;nb[1]=x+1<nw?k+1:-1;nb[2]=y?k-nw:-1;nb[3]=y+1<nh?k+nw:-1;
                for(j=0;j<4;j++) if(nb[j]>=0&&!sc->seen[nb[j]]) {
                    int nx=nb[j]%nw,ny=nb[j]/nw;sc->seen[nb[j]]=1;
                    if(g[(size_t)ny*step*stride+nx*step]<=limit)sc->queue[tail++]=(uint32_t)nb[j];
                }
            }
            {
                float bw=maxx-minx+1,bh=maxy-miny+1,r=sqrtf(tail/PI)*step;
                float px=sx/tail*step,py=sy/tail*step,ring=0,score;
                int count=0,j;
                if(tail<9||r<fmaxf(4,fminf(w,h)*.0125f)||tail>n/10||bw/bh<0.5f||bw/bh>2.0f||tail/(bw*bh)<0.45f||
                   minx==0||miny==0||maxx==nw-1||maxy==nh-1)continue;
                for(j=0;j<16;j++) {
                    float t=2*PI*j/16,v=sample(g,w,h,stride,px+cosf(t)*r*1.65f,py+sinf(t)*r*1.65f);
                    if(v>=0&&v<245){ring+=v;count++;}
                }
                if(count<10)continue;
                score=ring/count-dark/tail;
                if(score<15)continue;
                score*=tail/(bw*bh)*fminf(1,r/12);
                if(score>best){best=score;cx=px;cy=py;pr=r;}
            }
        }
    }
    if(best<0)return 0;
    /* Refine the pupil on its edge, rather than using dark-component area,
     * which shrinks when corneal reflections punch holes in the component. */
    {
        float px[RAYS],py[RAYS],fit[3]={0},scale=pr;
        int count=0,j,iteration,usable=1;
        for(j=0;j<RAYS;j++) {
            float t=2*PI*j/RAYS,dx=cosf(t),dy=sinf(t),r,rr=0,bestv=12;
            for(r=pr*.72f;r<=pr*1.4f;r+=.5f) {
                float v=edge(g,w,h,stride,cx,cy,dx,dy,r,fmaxf(1.5f,pr*.08f));
                if(v>bestv){bestv=v;rr=r;}
            }
            if(rr){
                rr=refine_edge(g,w,h,stride,cx,cy,dx,dy,rr,fmaxf(1.5f,pr*.08f));
                px[count]=dx*rr/scale;py[count]=dy*rr/scale;count++;
            }
        }
        for(iteration=0;iteration<3;iteration++) {
            float a[3][4]={{0}};int k,l,kept=0;
            for(j=0;j<count;j++) {
                float v[3]={px[j],py[j],1},q=px[j]*px[j]+py[j]*py[j];
                if(iteration&&fabsf(q-fit[0]*px[j]-fit[1]*py[j]-fit[2])>.22f)continue;
                for(k=0;k<3;k++){for(l=0;l<3;l++)a[k][l]+=v[k]*v[l];a[k][3]+=v[k]*q;}
                kept++;
            }
            if(kept<RAYS/2||!solve(a,fit)){usable=0;break;}
        }
        if(usable) {
            float dx=fit[0]/2,dy=fit[1]/2,q=fit[2]+dx*dx+dy*dy;
            if(q>.64f&&q<1.82f&&hypotf(dx,dy)<.25f) {
                cx+=dx*scale;cy+=dy*scale;pr=sqrtf(q)*scale;
            }
        }
    }
    {
        float radius=0,edge_best=0,r,maxr=fminf(w,h)*0.5f,px[RAYS],py[RAYS],fit[3]={0};
        int j,count=0,iteration,left=0,right=0;
        if(maxr>pr*4.5f)maxr=pr*4.5f;
        /* Vote around the whole circumference. Horizontal-only arcs change
         * behavior when the same eye is rotated into the portrait preview. */
        for(r=pr*1.45f;r<=maxr;r+=1) {
            float sum=0;int good=0;
            for(j=0;j<RAYS;j++) {
                float t=2*PI*j/RAYS,dx=cosf(t),dy=sinf(t),v;
                v=edge(g,w,h,stride,cx,cy,dx,dy,r,fmaxf(2,r*0.05f));
                if(v>8){sum+=fminf(v,40);good++;}
            }
            if(good>=RAYS/3&&sum>edge_best){edge_best=sum;radius=r;}
        }
        if(radius==0)return 0;
        for(j=0;j<RAYS;j++) {
            float t=2*PI*j/RAYS,dx=cosf(t),dy=sinf(t),bestv=12,rr=0;
            for(r=fmaxf(pr*1.4f,radius*.82f);r<=radius*1.18f;r+=1) {
                float v=edge(g,w,h,stride,cx,cy,dx,dy,r,fmaxf(2,radius*.05f));
                v-=80*fabsf(r-radius)/radius;
                if(v>bestv&&v<200){bestv=v;rr=r;}
            }
            if(rr) {
                rr=refine_edge(g,w,h,stride,cx,cy,dx,dy,rr,fmaxf(2,radius*.05f));
                px[count]=dx*rr/radius;py[count]=dy*rr/radius;count++;
            }
        }
        if(count<20)return 0;
        /* Robust centered ellipse x^2 A + xy B + y^2 C = 1.f */
        for(iteration=0;iteration<3;iteration++) {
            float a[3][4]={{0}};int kept=0,k,l;
            for(j=0;j<count;j++) {
                float v[3]={px[j]*px[j],px[j]*py[j],py[j]*py[j]};
                if(iteration&&fabsf(v[0]*fit[0]+v[1]*fit[1]+v[2]*fit[2]-1)>.25f)continue;
                for(k=0;k<3;k++){for(l=0;l<3;l++)a[k][l]+=v[k]*v[l];a[k][3]+=v[k];}
                kept++;
            }
            if(kept<16||!solve(a,fit))return 0;
        }
        {
            float disc=hypotf(fit[0]-fit[2],fit[1]);
            float lo=(fit[0]+fit[2]-disc)/2,hi=(fit[0]+fit[2]+disc)/2;
            float rx,ry,ang,error=0;int good=0,size;
            if(lo<=0||hi<=0)return 0;
            rx=radius/sqrtf(lo);ry=radius/sqrtf(hi);
            ang=.5f*atan2f(fit[1],fit[0]-fit[2])+PI/2;
            if(rx>pr*4.7f||ry<pr*1.3f||ry/rx<.55f)return 0;
            for(j=0;j<count;j++) {
                float e=fabsf(fit[0]*px[j]*px[j]+fit[1]*px[j]*py[j]+fit[2]*py[j]*py[j]-1);
                if(e<.25f){good++;error+=e;if(px[j]<0)left++;else right++;}
            }
            if(good<20||left<7||right<7||error/good>.15f)return 0;
            /* A fit to random local maxima is not a limbus. Confirm a broad
             * dark-to-light transition using samples away from selected edges. */
            {
                float sum=0,sum2=0;int valid=0;
                for(j=0;j<RAYS;j++) {
                    float t=2*PI*j/RAYS,dx=cosf(t),dy=sinf(t);
                    float rr=1/hypotf(cosf(t-ang)/rx,sinf(t-ang)/ry);
                    float a=sample(g,w,h,stride,cx+dx*rr*.82f,cy+dy*rr*.82f);
                    float b=sample(g,w,h,stride,cx+dx*rr*.88f,cy+dy*rr*.88f);
                    float c=sample(g,w,h,stride,cx+dx*rr*1.12f,cy+dy*rr*1.12f);
                    float d=sample(g,w,h,stride,cx+dx*rr*1.18f,cy+dy*rr*1.18f),v;
                    if(a<0||b<0||c<0||d<0||a>245||b>245||c>245||d>245)continue;
                    v=(c+d-a-b)*.5f;sum+=v;sum2+=v*v;valid++;
                }
                if(valid<RAYS/4)return 0;
                {
                    float mean=sum/valid;
                    float variance=fmaxf(0,sum2/valid-mean*mean);
                    if(mean<8||mean<3*sqrtf(variance/valid))return 0;
                }
            }
            size=(int)ceilf(2*rx*1.4f);
            /* The selected eye rectangle need not contain presentation padding. */
            if(size>w)size=w;if(size>h)size=h;
            {
                float ex=hypotf(rx*cosf(ang),ry*sinf(ang));
                float ey=hypotf(rx*sinf(ang),ry*cosf(ang));
                ex*=EDGE_KEEP;ey*=EDGE_KEEP;
                if(cx-ex<0||cy-ey<0||cx+ex>=w||cy+ey>=h)return 0;
            }
            x=(int)floorf(cx-size/2.0f);y=(int)floorf(cy-size/2.0f);
            if(x<0)x=0;if(y<0)y=0;
            if(x+size>w)x=w-size;if(y+size>h)y=h-size;
            out->cx=(float)cx;out->cy=(float)cy;out->pupil_radius=(float)pr;
            out->rx=(float)rx;out->ry=(float)ry;out->angle=(float)ang;
            out->confidence=(float)((float)good/RAYS*(1-error/good));
            out->x=x;out->y=y;out->size=size;
        }
    }
    return 1;
}

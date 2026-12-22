// SPDX-License-Identifier: GPL-3.0-or-later
// Windows x64. Only plain buffers cross the worker boundary.
#define WIN32_LEAN_AND_MEAN
#include <windows.h>
#include <math.h>
#include <stdint.h>
#include <stdlib.h>
#include <string.h>
typedef struct { float x,y,z; } V;
typedef struct { float u,v; V p,c,d,t,b,n; } Corner;
typedef struct { V org; float near_t; V dir; float time,far_t; unsigned mask,id,flags;
    V ng; float u,v; unsigned prim,geom,instances[64]; } RayHit;
typedef struct {
    void (*trace)(void*,RayHit*,void*);
    void *scene;
    Corner *corners;
    unsigned *loops;
    V *high, factor;
    float *pixels;
    unsigned char *covered;
    int size,count,faces;
    float extrusion,eps;
    volatile LONG row,failed;
    unsigned char *refine;
    unsigned *chart;
    int samples;
} Job;
static inline V add(V a,V b){return (V){a.x+b.x,a.y+b.y,a.z+b.z};}
static inline V mul(V a,float s){return (V){a.x*s,a.y*s,a.z*s};}
static inline float dot(V a,V b){return a.x*b.x+a.y*b.y+a.z*b.z;}
static inline V cross(V a,V b){return (V){a.y*b.z-a.z*b.y,a.z*b.x-a.x*b.z,a.x*b.y-a.y*b.x};}
static inline V unit(V a){float q=dot(a,a);return q>1e-30f?mul(a,1/sqrtf(q)):(V){0};}
static inline V mix(V a,V b,V c,float u,float v){
    return add(a,add(mul(add(b,mul(a,-1)),u),mul(add(c,mul(a,-1)),v)));
}
#define INTERP(field) mix(a.field,b.field,c.field,u,v)
static inline V sample_ray(Job *j, RayHit *hit, Corner a, Corner b, Corner c, float u,float v,int *valid){
    V origin=INTERP(c),dir=INTERP(d);
    if(j->extrusion>=0){
        dir=unit(dir);
        origin=add(origin,mul(dir,j->extrusion));
    } else {
        V delta=add(origin,mul(INTERP(p),-1));
        if(dot(delta,delta)>1e-24f)dir=delta;
        dir=unit(dir);
    }
    if(dot(dir,dir)<.5f)return (V){0,0,1};
    hit->org=add(origin,mul(dir,j->eps));hit->dir=mul(dir,-1);
    hit->far_t=1e30f;hit->geom=UINT32_MAX;
    j->trace(j->scene,hit,NULL);
    if(hit->geom==UINT32_MAX||hit->prim>=j->faces)return (V){0,0,1};
    V *h=j->high+3*hit->prim;
    V normal=mix(h[0],h[1],h[2],hit->u,hit->v);
    V t=INTERP(t),bit=INTERP(b),z=INTERP(n),co=cross(bit,z);
    float hand=dot(t,co);
    V local={dot(normal,co),dot(normal,cross(z,t)),dot(normal,cross(t,bit))};
    if(fabsf(hand)<1e-12f)local=(V){dot(t,normal),dot(bit,normal),dot(z,normal)};
    else if(hand<0)local=mul(local,-1);
    *valid=1;
    return unit(local);
}

static DWORD WINAPI render(void *data){
    Job *j=data;
    _Alignas(16) RayHit hit={0};
    hit.mask=UINT32_MAX;
    int n=j->size;
    // Separate scanline bands preserve face order even on overlapping UVs.
    for(int y0;(y0=InterlockedExchangeAdd(&j->row,16))<n;){
        for(int i=0;i<3*j->count;i+=3){
            Corner a=j->corners[j->loops[i]], b=j->corners[j->loops[i+1]], c=j->corners[j->loops[i+2]];
            double x0=a.u*n-.5, y=a.v*n-.5, xb=b.u*n-.5,yb=b.v*n-.5,xc=c.u*n-.5,yc=c.v*n-.5;
            double lo=fmax(y0,fmin(y,fmin(yb,yc))-0.001),hi=fmin(min(n,y0+16)-1,fmax(y,fmax(yb,yc))+0.001);
            if(lo>hi)continue;
            double l=fmax(0,fmin(x0,fmin(xb,xc))-0.001),r=fmin(n-1,fmax(x0,fmax(xb,xc))+0.001);
            if(l>r)continue;
            xb-=x0;yb-=y;xc-=x0;yc-=y;
            double det=xb*yc-xc*yb;
            if(fabs(det)<1e-16)continue;
            for(int iy=(int)ceil(lo);iy<=hi;iy++)for(int ix=(int)ceil(l);ix<=r;ix++){
                double du=((ix-x0)*yc-(iy-y)*xc)/det,dv=((iy-y)*xb-(ix-x0)*yb)/det;
                if(du< -1e-7||dv< -1e-7||du+dv>1.0000001)continue;
                int idx=iy*n+ix;
                j->covered[idx]=1;
                float u=du,v=dv;
                int valid=0;
                V local=sample_ray(j,&hit,a,b,c,u,v,&valid);
                if(!valid)continue;
                if(j->refine)j->covered[idx]=2;
                float *out=j->pixels+4*idx;
                out[0]=.5f+j->factor.x*local.x;out[1]=.5f+j->factor.y*local.y;out[2]=.5f+j->factor.z*local.z;
            }
        }
    }
    return 0;
}

// Each offset is expressed in sixteenths of a pixel. Each pattern has zero mean.
static const int offsets[][2]={
    {-4,-4},{4,4},
    {-2,-6},{6,-2},{-6,2},{2,6},
    {1,-3},{-1,3},{5,1},{-3,-5},{-5,5},{-7,-1},{3,7},{7,-7}
};
typedef struct { V sum; unsigned chart,mask; } Pixel;
static DWORD WINAPI multisample(void *data){
    Job *j=data;
    _Alignas(16) RayHit hit={0};
    hit.mask=UINT32_MAX;
    int n=j->size, samples=j->samples;
    Pixel *band=malloc(16*n*sizeof(Pixel));
    if(!band){ InterlockedExchange(&j->failed,1); return 0; }
    for(int y0;(y0=InterlockedExchangeAdd(&j->row,16))<n;){
        int end=min(n,y0+16);
        memset(band,0,16*n*sizeof(Pixel));
        // Walk backwards to give stacked islands deterministic last-face priority.
        for(int i=3*j->count-3;i>=0;i-=3){
            Corner a=j->corners[j->loops[i]], b=j->corners[j->loops[i+1]], c=j->corners[j->loops[i+2]];
            double x=a.u*n-.5,y=a.v*n-.5,xb=b.u*n-.5,yb=b.v*n-.5,xc=c.u*n-.5,yc=c.v*n-.5;
            double lo=fmax(y0,fmin(y,fmin(yb,yc))-.5),hi=fmin(end-1,fmax(y,fmax(yb,yc))+.5);
            if(lo>hi)continue;
            double l=fmax(0,fmin(x,fmin(xb,xc))-.5),r=fmin(n-1,fmax(x,fmax(xb,xc))+.5);
            if(l>r)continue;
            xb-=x;yb-=y;xc-=x;yc-=y;
            double det=xb*yc-xc*yb;
            if(fabs(det)<1e-16)continue;
            unsigned chart=j->chart[i/3];
            for(int iy=(int)ceil(lo);iy<=hi;iy++)for(int ix=(int)ceil(l);ix<=r;ix++){
                if(j->refine && !j->refine[iy*n+ix])continue;
                Pixel *p=band+(iy-y0)*n+ix;
                if(p->mask && p->chart!=chart)continue;
                for(int k=0;k<samples;k++){
                    if(p->mask & (1u<<k))continue;
                    const int *shift=offsets[samples-2+k];
                    double dx=ix-x+shift[0]/16.,dy=iy-y+shift[1]/16.;
                    double u=(dx*yc-dy*xc)/det,v=(dy*xb-dx*yb)/det;
                    if(u< -1e-7||v< -1e-7||u+v>1.0000001)continue;
                    int valid=0;
                    V local=sample_ray(j,&hit,a,b,c,u,v,&valid);
                    p->sum=add(p->sum,local);
                    p->chart=chart;
                    p->mask|=1u<<k;
                }
            }
        }
        for(int k=0;k<(end-y0)*n;k++){
            if(!band[k].mask)continue;
            int idx=y0*n+k;
            j->covered[idx]=1;
            V local=unit(band[k].sum);
            if(dot(local,local)<.5f)local=(V){0,0,1};
            float *out=j->pixels+4*idx;
            out[0]=.5f+j->factor.x*local.x;
            out[1]=.5f+j->factor.y*local.y;
            out[2]=.5f+j->factor.z*local.z;
        }
    }
    free(band);
    return 0;
}

static void mark_edges(Job *j){
    int n=j->size;
    for(int i=0;i<n*n;i++){
        int neighbors[4]={1,n,n-1,n+1};
        for(int k=0;k<4;k++){
            int b=i+neighbors[k];
            if(b>=n*n || (k==2 && i%n==0) || ((k==0||k==3) && i%n==n-1))continue;
            float *p=j->pixels+i*4,*q=j->pixels+b*4;
            float x=p[0]-q[0],y=p[1]-q[1],z=p[2]-q[2];
            // A normal discontinuity of about 5 degrees or a change in coverage.
            if(j->covered[i]!=j->covered[b] || x*x+y*y+z*z>.0019f)
                j->refine[i]=j->refine[b]=1;
        }
    }
}

static void run_workers(Job *job,LPTHREAD_START_ROUTINE worker){
    job->row=0;
    HANDLE pool[32];int used=0;
    int threads=min(32,GetActiveProcessorCount(ALL_PROCESSOR_GROUPS));
    for(int i=1;i<threads;i++){
        HANDLE h=CreateThread(NULL,0,worker,job,0,NULL);
        if(h)pool[used++]=h;
    }
    worker(job);
    for(int i=0;i<used;i++){WaitForSingleObject(pool[i],INFINITE);CloseHandle(pool[i]);}
}
#define GET(ret,name,...) ret (*name)(__VA_ARGS__)=(void*)GetProcAddress(lib,#name); if(!name)return 0
__declspec(dllexport) int project_aa(HMODULE lib,Corner *corners,unsigned *loops,V *xyz,unsigned *faces,V *high,
    float *pixels,unsigned char *covered,V *factor,int size,int count,int vertices,int triangles,float extrusion,float eps,int samples,unsigned *chart){
    GET(void*,rtcNewDevice,const char*);
    GET(void*,rtcNewScene,void*);
    GET(void*,rtcNewGeometry,void*,int);
    GET(void*,rtcSetNewGeometryBuffer,void*,int,unsigned,int,size_t,size_t);
    GET(void,rtcCommitGeometry,void*);
    GET(unsigned,rtcAttachGeometry,void*,void*);
    GET(void,rtcReleaseGeometry,void*);
    GET(void,rtcCommitScene,void*);
    GET(int,rtcGetDeviceError,void*);
    GET(void,rtcIntersect1,void*,RayHit*,void*);
    GET(void,rtcReleaseScene,void*);
    GET(void,rtcReleaseDevice,void*);
    int ok=0;
    void *dev=rtcNewDevice(NULL);
    if(!dev)return 0;
    void *scene=rtcNewScene(dev),*geom=rtcNewGeometry(dev,0);
    if(!scene||!geom)goto done;
    void *points=rtcSetNewGeometryBuffer(geom,1,0,0x9003,12,vertices);
    void *indices=rtcSetNewGeometryBuffer(geom,0,0,0x5003,12,triangles);
    if(!points||!indices)goto done;
    memcpy(points,xyz,12ull*vertices);memcpy(indices,faces,12ull*triangles);
    rtcCommitGeometry(geom);
    if(rtcAttachGeometry(scene,geom)==UINT32_MAX)goto done;
    rtcCommitScene(scene);
    if(rtcGetDeviceError(dev))goto done;
    Job job={rtcIntersect1,scene,corners,loops,high,*factor,pixels,covered,size,count,triangles,extrusion,eps,0};
    job.chart=chart;
    job.samples=samples==0?8:samples;
    if(samples==0){
        job.refine=calloc(size*size,1);
        if(!job.refine)goto done;
        run_workers(&job,render);
        mark_edges(&job);
    }
    if(samples==1)run_workers(&job,render);
    else if(chart && (samples==0||samples==2||samples==4||samples==8))run_workers(&job,multisample);
    else job.failed=1;
    free(job.refine);
    ok=!job.failed && !rtcGetDeviceError(dev);
done:
    if(geom)rtcReleaseGeometry(geom);
    if(scene)rtcReleaseScene(scene);
    rtcReleaseDevice(dev);
    return ok;
}

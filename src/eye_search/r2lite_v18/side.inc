/* Side support in upright face coordinates via RotPixels. */
static NOINLINE int support(const RotPixels *im,int cx,int x,int y,int h,int sign){
    int lo=(h+32)/64,r=(h+8)/16,best=0;
    for(int i=8;i<=24;i++){
        int u=x+sign*((i*h+32)/64);
        if(2*ab(u-cx)>h || u<r+lo || u>=640-r-lo)continue;
        for(int j=-6;j<=6;j++){
            int v=y+(j*h+(j<0?-32:32))/64;
            if(v<r+lo || v>=480-r-lo)continue;
            best=max2(best,rcontrast(im,u,v,lo,r));
        }
    }
    return best;
}
static NOINLINE int choose_side(const RotPixels *im,int cx,int h,const Suggestion *a,u32 *evidence){
    int left=support(im,cx,a->x,a->y,h,-1),right=support(im,cx,a->x,a->y,h,1);
    *evidence=left|(right<<8);
    int high=max2(left,right),weak=min2(left,right);
    if(a->contrast<32 || high<22 || high-weak<10 || 2*high<3*weak)return -1;
    return left>right?0:2;
}

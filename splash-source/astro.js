/* Sky arithmetic for Albuquerque's city centre. Times are milliseconds, angles degrees unless noted. */
const R=Math.PI/180,CITY={lat:35.084,lon:-106.651,km:1.6},ZONE="America/Denver",days=t=>t/864e5+2440587.5-2451545,mod=x=>(x%360+360)%360;
const sidereal=t=>mod(280.46062+360.98564737*days(t));
/* Direction in the sky of something at a right ascension and declination: how high, and the compass bearing. */
function altaz(ra,dec,t){const H=(sidereal(t)+CITY.lon-ra)*R,d=dec*R,l=CITY.lat*R,s=Math.sin(d)*Math.sin(l)+Math.cos(d)*Math.cos(l)*Math.cos(H);
 return{alt:Math.asin(s)/R,az:mod(Math.atan2(-Math.cos(d)*Math.sin(H),Math.sin(d)*Math.cos(l)-Math.cos(d)*Math.sin(l)*Math.cos(H))/R)}}
const equatorial=(x,y,z)=>{const e=23.4393*R,Y=y*Math.cos(e)-z*Math.sin(e),Z=y*Math.sin(e)+z*Math.cos(e);return{ra:mod(Math.atan2(Y,x)/R),dec:Math.atan2(Z,Math.hypot(x,Y))/R}};
/* JPL's approximate planet orbits, good to a small fraction of a degree until 2050. */
const ORBITS={Mercury:[.38709927,.20563593,7.00497902,252.2503235,77.45779628,48.33076593,37e-8,1906e-8,-.00594749,149472.67411175,.16047689,-.12534081],
 Venus:[.72333566,.00677672,3.39467605,181.9790995,131.60246718,76.67984255,39e-7,-4107e-8,-.0007889,58517.81538729,.00268329,-.27769418],
 Earth:[1.00000261,.01671123,-1531e-8,100.46457166,102.93768193,0,562e-8,-4392e-8,-.01294668,35999.37244981,.32327364,0],
 Mars:[1.52371034,.0933941,1.84969142,-4.55343205,-23.94362959,49.55953891,1847e-8,7882e-8,-.00813131,19140.30268499,.44441088,-.29257343],
 Jupiter:[5.202887,.04838624,1.30439695,34.39644051,14.72847983,100.47390909,-11607e-8,-13253e-8,-.00183714,3034.74612775,.21252668,.20469106],
 Saturn:[9.53667594,.05386179,2.48599187,49.95424423,92.59887831,113.66242448,-.0012506,-50991e-8,.00193609,1222.49362201,-.41897216,-.28867794]};
function around(n,t){const o=ORBITS[n],T=days(t)/36525,[a,e,i,L,w,N]=[0,1,2,3,4,5].map(k=>o[k]+o[k+6]*T),M=mod(L-w)*R;let E=M;for(let k=0;k<9;k++)E-=(E-e*Math.sin(E)-M)/(1-e*Math.cos(E));
 const x=a*(Math.cos(E)-e),y=a*Math.sqrt(1-e*e)*Math.sin(E),p=(w-N)*R,q=N*R,I=i*R,u=x*Math.cos(p)-y*Math.sin(p),v=x*Math.sin(p)+y*Math.cos(p);
 return[u*Math.cos(q)-v*Math.cos(I)*Math.sin(q),u*Math.sin(q)+v*Math.cos(I)*Math.cos(q),v*Math.sin(I)]}
const planet=(n,t)=>{const e=around("Earth",t),p=n==="Sun"?[0,0,0]:around(n,t);return equatorial(p[0]-e[0],p[1]-e[1],p[2]-e[2])};
function moonAt(t){const d=days(t),s=x=>Math.sin(x*R),L=218.316+13.17639648*d,D=297.85+12.19074912*d,M=357.529+.98560028*d,A=134.963+13.06499295*d,F=93.272+13.22935*d,
 l=(L+6.289*s(A)+1.274*s(2*D-A)+.658*s(2*D)+.214*s(2*A)-.186*s(M)-.114*s(2*F))*R,b=(5.128*s(F)+.281*s(A+F)+.278*s(A-F)+.173*s(2*D-F))*R;
 return equatorial(Math.cos(b)*Math.cos(l),Math.cos(b)*Math.sin(l),Math.sin(b))}
/* The space station: its orbit from the published elements with the main effects of Earth's bulge and the thin air. */
function station([a,b]){
 const f=(s,i,j)=>+s.slice(i,j),yy=f(a,18,20),epoch=Date.UTC(yy<57?2000+yy:1900+yy,0,1)+(f(a,20,32)-1)*864e5,J=.00108262998,inc=f(b,8,16)*R,N0=f(b,17,25)*R,e=+("0."+b.slice(26,33)),w0=f(b,34,42)*R,M0=f(b,43,51)*R,rev=f(b,52,63),drag=f(a,33,43),
  n=rev*2*Math.PI/1440,c=Math.cos(inc),S=Math.sin(inc),k3=3*c*c-1,a1=(.0743669161/n)**(2/3),d1=.75*J*k3/(1-e*e)**1.5/a1**2,A0=a1*(1-d1*(1/3+d1*(1+134*d1/81))),d0=.75*J*k3/(1-e*e)**1.5/A0**2,A=(.0743669161/(n/(1+d0)))**(2/3),p=A*(1-e*e),q=J*n/(p*p);
 const f2=t=>{const m=(t-epoch)/6e4,D=m/1440,M=M0+n*m+2*Math.PI*drag*D*D,w=w0+.75*q*(5*c*c-1)*m,N=N0-1.5*q*c*m;let E=M;for(let k=0;k<5;k++)E=M+e*Math.sin(E);
  const v=Math.atan2(Math.sqrt(1-e*e)*Math.sin(E),Math.cos(E)-e),u=v+w,r=A*(1-e*Math.cos(E)),j=.5*J/p,h=j/p,r2=(r*(1-1.5*h*k3)+.5*j*S*S*Math.cos(2*u))*6378.135,u2=u-.25*h*(7*c*c-1)*Math.sin(2*u),N2=N+1.5*h*c*Math.sin(2*u),i2=inc+1.5*h*c*S*Math.cos(2*u);
  return[r2*(Math.cos(u2)*Math.cos(N2)-Math.sin(u2)*Math.cos(i2)*Math.sin(N2)),r2*(Math.cos(u2)*Math.sin(N2)+Math.sin(u2)*Math.cos(i2)*Math.cos(N2)),r2*Math.sin(u2)*Math.sin(i2)]};
 f2.epoch=epoch;return f2}
function below([x,y,z],t){const lon=mod(Math.atan2(y,x)/R-sidereal(t)+180)-180,h=Math.hypot(x,y);let l=Math.atan2(z,h);for(let k=0;k<4;k++){const C=1/Math.sqrt(1-.00669438*Math.sin(l)**2);l=Math.atan2(z+6378.137*C*.00669438*Math.sin(l),h)}return{lat:l/R,lon}}
function seen(pos,t){ // from the city: how high, which way, how far, and whether the sun is on it
 const l=CITY.lat*R,s=(sidereal(t)+CITY.lon)*R,C=6378.137/Math.sqrt(1-.00669438*Math.sin(l)**2),o=[(C+CITY.km)*Math.cos(l)*Math.cos(s),(C+CITY.km)*Math.cos(l)*Math.sin(s),(C*(1-.00669438)+CITY.km)*Math.sin(l)],d=pos.map((v,i)=>v-o[i]),km=Math.hypot(...d),
  E=-Math.sin(s)*d[0]+Math.cos(s)*d[1],N=-Math.sin(l)*Math.cos(s)*d[0]-Math.sin(l)*Math.sin(s)*d[1]+Math.cos(l)*d[2],U=Math.cos(l)*Math.cos(s)*d[0]+Math.cos(l)*Math.sin(s)*d[1]+Math.sin(l)*d[2],
  q=planet("Sun",t),sun=[Math.cos(q.dec*R)*Math.cos(q.ra*R),Math.cos(q.dec*R)*Math.sin(q.ra*R),Math.sin(q.dec*R)],along=pos.reduce((a,v,i)=>a+v*sun[i],0);
 return{alt:Math.asin(U/km)/R,az:mod(Math.atan2(E,N)/R),lit:along>0||Math.sqrt(Math.max(0,pos.reduce((a,v)=>a+v*v,0)-along*along))>6378}}
/* Flyovers you can see by eye: the sky is dark, the station is sunlit, and it climbs above 20 degrees. */
function flyovers(where,from,span){const out=[];let p=null;
 for(let t=from;t<from+span;t+=1e4){const s=seen(where(t),t);
  if(s.alt<-25){t+=3e5;continue}
  const q=planet("Sun",t),ok=s.alt>10&&s.lit&&altaz(q.ra,q.dec,t).alt<-6;
  if(ok){p||={start:t,from:s.az,top:0};p.end=t;p.to=s.az;if(s.alt>p.top){p.top=s.alt;p.high=t;p.way=s.az}}
  else if(p){if(p.top>=20&&p.end-p.start>=6e4)out.push(p);p=null}}
 return out}
const COMPASS=["north","northeast","east","southeast","south","southwest","west","northwest"],compass=a=>COMPASS[Math.round(a/45)%8];

import re, subprocess,sys, pathlib,urllib.request,html
folder = pathlib.Path(__file__).resolve().parent
uv,python=sys.argv[1:]
for kind,req in [('api','requirements.txt'),('speech','requirements-speech.txt')]:
    subprocess.run([uv,'pip','compile','--no-annotate','--no-header','--no-config','--python',python,'--only-binary',':all:','--no-progress','--generate-hashes','--no-emit-package','torch','--no-emit-package','torchaudio','-q',req, *(['installer/transport.txt'] if kind=='api' else []),'-o',str(folder/(kind+'.lock'))],check=True)
for variant in ['cpu','cu128']:
    lines=[]
    for package in ('torch','torchaudio'):
        index='https://download.pytorch.org/whl/'+variant+'/'+package+'/'
        data=html.unescape(urllib.request.urlopen(index,timeout=30).read().decode())
        from urllib.parse import unquote
        links = [s for s in re.findall('href="([^"]+)"',data) if (package+'-2.11.0+'+variant+'-cp313-cp313-win_amd64.whl') in unquote(s)]
        assert len(links)==1 and re.search(r'#sha256=[a-f0-9]{64}$',links[0]),links
        link=links[0]
        assert link.startswith('https://download.pytorch.org/') or link.startswith('https://download-r2.pytorch.org/'),link
        lines.append(package+' @ '+link)
    (folder/(variant+'.lock')).write_text('\n'.join(lines)+'\n',encoding='ascii')

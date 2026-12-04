"""Offline image admission tests; no Docker, network or image build.

Only tiny local Python children exercise pipe draining/deadline/reaping. Git
object responses and Docker responses are synthetic and explicitly mocked.
"""
import hashlib
from dataclasses import replace
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0,str(Path(__file__).resolve().parent))
import images as m


class Clock:
    def __init__(self): self.value=10.
    def __call__(self): return self.value


class BudgetTests(unittest.TestCase):
    def test_one4500_budget_build3600_reserve900_cleanup180(self):
        clock=Clock();budget=m._Deadline(clock=clock)
        self.assertEqual((m._TOTAL,m._BUILD,m._CLEANUP),(4500,3600,180))
        self.assertEqual(budget.build_seconds(),3600)
        clock.value+=125
        self.assertEqual(budget.build_seconds(),3475)
        clock.value+=3475
        self.assertEqual(budget.experiment_seconds(),720)
        clock.value+=720
        self.assertEqual(budget.remaining(),180)
        with self.assertRaisesRegex(m.proof.InfrastructureFailure,'experiment-reserve'):budget.experiment_seconds()
        with self.assertRaisesRegex(m.proof.InfrastructureFailure,'build-reserve'):budget.build_seconds()
        clock.value+=180
        with self.assertRaisesRegex(m.proof.InfrastructureFailure,'deadline'):budget.remaining()

    def test_source_work_consumes_build_allowance_before_first_build(self):
        clock=Clock();budget=m._Deadline(clock=clock);original_end=budget.end
        clock.value+=600
        self.assertEqual(budget.build_seconds(),3000)
        self.assertEqual(budget.build_end,3610)
        clock.value+=2999
        self.assertEqual(budget.build_seconds(),1)
        clock.value+=1
        with self.assertRaisesRegex(m.proof.InfrastructureFailure,'build-reserve'):budget.build_seconds()
        self.assertEqual(budget.experiment_seconds(),720)
        self.assertEqual(budget.end,original_end)

    def test_larger_outer_window_keeps_existing_experiment_maximum(self):
        clock=Clock();budget=m._Deadline(clock=clock)
        self.assertEqual(budget.experiment_seconds(),2400)
        self.assertEqual(m._EXPERIMENT_MIN,720)
        self.assertEqual(m.runtime.MAX_SECONDS,600)

    def test_nonfinite_reversed_clock_and_late_capture_refuse(self):
        for value in (float('nan'),float('inf'),-1,True):
            with self.subTest(value=value),self.assertRaises(m.proof.EvidenceError):m._Deadline(clock=lambda:value)
        clock=Clock();budget=m._Deadline(clock=clock);clock.value-=1
        with self.assertRaisesRegex(m.proof.EvidenceError,'clock'):budget.remaining()
        clock=Clock();budget=m._Deadline(clock=clock)
        def capture(*args,**kwargs):
            self.assertEqual(kwargs['timeout'],600);clock.value+=4501
            return m.runtime.Capture(0,b'late',b'')
        with patch.object(m.runtime,'bounded_command',side_effect=capture),self.assertRaises(m.proof.InfrastructureFailure):
            budget.capture(['synthetic'],timeout=9999)

    def test_verifier_transports_restore_normal_and_exception(self):
        for failure in (False,True):
            client=object.__new__(m.runtime.ReadOnlyGh);client.capture=m.runtime.bounded_command
            original=m.runtime.release_record.git;budget=m._Deadline()
            try:
                with m._verification_transport(client,budget):
                    self.assertNotEqual(m.runtime.release_record.git,original)
                    if failure:raise ValueError('synthetic')
            except ValueError:pass
            self.assertIs(m.runtime.release_record.git,original)
            self.assertIs(client.capture,m.runtime.bounded_command)

    def test_verifier_foreign_replacement_untouched_and_no_call(self):
        client=object.__new__(m.runtime.ReadOnlyGh);client.capture=m.runtime.bounded_command
        original=m.runtime.release_record.git;calls=[]
        foreign=lambda *a,**kw:calls.append(1)
        try:
            with self.assertRaisesRegex(m.proof.EvidenceError,'transport-replaced'):
                with m._verification_transport(client,m._Deadline()):
                    client.capture=foreign
            self.assertIs(client.capture,foreign);self.assertEqual(calls,[])
        finally:m.runtime.release_record.git=original

    def test_git_bridge_clamps_without_changing_command_semantics(self):
        client=object.__new__(m.runtime.ReadOnlyGh);client.capture=m.runtime.bounded_command
        budget=m._Deadline();calls=[]
        def capture(argv,**kwargs):calls.append((argv,kwargs));return m.runtime.Capture(1,b'',b'')
        with patch.object(budget,'capture',side_effect=capture):
            with m._verification_transport(client,budget):
                result=m.runtime.release_record.git(Path('.'),['merge-base','--is-ancestor','a'*40,'b'*40],code='synthetic')
                self.assertEqual(result.returncode,1)
        self.assertEqual(calls[0][0][:3],['git','-C','.']);self.assertEqual(calls[0][1]['timeout'],30)


class SourceTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup);self.root=Path(self.tmp.name).resolve()

    @staticmethod
    def reader(raw):
        source=object.__new__(m._Source);source.git=lambda *a,**kw:raw;return source

    def test_tree_closed_regular_paths_no_case_or_device_collisions(self):
        record=lambda name,mode='100644':mode.encode()+b' blob '+b'a'*40+b'\t'+name.encode()+b'\0'
        source=self.reader(record('a/file.go'))
        self.assertEqual(source.inventory('x'),{'a/file.go':'a'*40})
        for raw in (record('../outside'),record('a/../../x'),record('CON.txt'),record('a.'),
                    record('a','100755'),record('link','120000'),record('a')+record('A'),record('a')[:-1]):
            with self.subTest(raw=raw),self.assertRaises(m.proof.EvidenceError):self.reader(raw).inventory('x')

    def test_exact_blob_framing_and_git_content_identity(self):
        data=b'public source\n';oid=hashlib.sha1(b'blob '+str(len(data)).encode()+b'\0'+data).hexdigest()
        raw=oid.encode()+b' blob '+str(len(data)).encode()+b'\n'+data+b'\n'
        self.assertEqual(self.reader(raw).blobs({'a':oid}),{'a':data})
        for changed in (raw+b'junk',raw[:-1],raw.replace(b'public',b'changed'),raw.replace(b' blob ',b' tree ')):
            with self.subTest(changed=changed),self.assertRaises(m.proof.EvidenceError):self.reader(changed).blobs({'a':oid})

    def test_context_create_only_extra_missing_changed_refuse(self):
        root=self.root/'context';blobs={'a/b.py':b'a\n','c':b'c'}
        m._export(root,blobs)
        with self.assertRaises(m.proof.EvidenceError):m._export(root,blobs)
        (root/'c').write_bytes(b'changed')
        with self.assertRaises(m.proof.EvidenceError):m._check_export(root,blobs)
        (root/'c').write_bytes(b'c');(root/'extra').write_bytes(b'x')
        with self.assertRaises(m.proof.EvidenceError):m._check_export(root,blobs)
        (root/'extra').unlink();(root/'c').unlink()
        with self.assertRaises(m.proof.EvidenceError):m._check_export(root,blobs)

    def test_role_contexts_bind_all_current_source_and_exact_closed_inputs(self):
        blobs,pins=source_blobs()
        with patch.multiple(m,**pins):
            values=m._role_inputs(blobs)
            self.assertEqual(len(values['graph']),16)
            self.assertEqual(len(values['controller']),4)
            self.assertEqual(values['fixture'],blobs);self.assertEqual(values['candidate'],blobs)
            changed={**blobs,'release/staging/bootstrap/new.go':b'new source'}
            self.assertIn('release/staging/bootstrap/new.go',m._role_inputs(changed)['fixture'])
            for role in ('fixture','controller','candidate'):
                with self.subTest(role=role),self.assertRaisesRegex(m.proof.EvidenceError,'ignore-override'):
                    m._role_inputs({**blobs,m._RECIPES[role][0]+'.dockerignore':b'*'})
            for path in ['.dockerignore',m._RECIPES['graph'][0]+'.dockerignore',m._RECIPES['fixture'][0]]:
                with self.subTest(path=path),self.assertRaises(m.proof.EvidenceError):
                    m._role_inputs({**blobs,path:b'changed'})
            with self.assertRaisesRegex(m.proof.EvidenceError,'graph-inputs'):
                m._role_inputs({**blobs,'release/staging/graphstub/new.go':b'new'})


    @staticmethod
    def current_recipe_blobs():
        root=Path(__file__).resolve().parents[2]
        paths={'.dockerignore','go.mod','go.sum',
               'release/compat/controller.py','release/compat/sweep.py','release/compat/proof.py'}
        paths.update(recipe for recipe,_ in m._RECIPES.values())
        paths.add(m._RECIPES['graph'][0]+'.dockerignore')
        paths.update(path.relative_to(root).as_posix()
                     for path in (root/'release/staging/graphstub').rglob('*.go')
                     if not path.name.endswith('_test.go'))
        return {path:(root/path).read_bytes() for path in sorted(paths)}

    def test_current_source_recipe_pins_admit_all_four_roles(self):
        blobs=self.current_recipe_blobs()
        self.assertEqual({role:recipe for role,(recipe,_) in m._RECIPES.items()}, {
            'graph':'docker/staging/graph-stub.Dockerfile',
            'controller':'release/compat/controller.Dockerfile',
            'fixture':'release/compat/fixture.Dockerfile',
            'candidate':'docker/release/web.Dockerfile'})
        roles=m._role_inputs(blobs)
        self.assertEqual(set(roles),set(m._RECIPES))
        for role,(recipe,digest) in m._RECIPES.items():
            self.assertEqual(hashlib.sha256(blobs[recipe]).hexdigest(),digest)
            self.assertEqual(roles[role][recipe],blobs[recipe])

    def test_current_source_recipe_single_byte_changes_are_rejected(self):
        blobs=self.current_recipe_blobs()
        m._role_inputs(blobs)
        for role,(recipe,_) in m._RECIPES.items():
            with self.subTest(role=role):
                data=blobs[recipe]
                self.assertTrue(data)
                changed={**blobs,recipe:bytes([data[0]^1])+data[1:]}
                with self.assertRaisesRegex(m.proof.EvidenceError,'^admission-recipe-unsupported$'):
                    m._role_inputs(changed)

    def test_current_source_recipe_missing_files_are_rejected(self):
        blobs=self.current_recipe_blobs()
        m._role_inputs(blobs)
        for role,(recipe,_) in m._RECIPES.items():
            with self.subTest(role=role):
                missing=dict(blobs)
                del missing[recipe]
                with self.assertRaisesRegex(m.proof.EvidenceError,'^admission-recipe-unsupported$'):
                    m._role_inputs(missing)


class BuildTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup);self.root=Path(self.tmp.name)

    def test_fixed_command_no_push_auth_arbitrary_args(self):
        args=m._build_command(self.root/'docker-buildx.exe',self.root/'context',self.root,'a'*40,'candidate','default')
        self.assertEqual(args[:4],[str(self.root/'docker-buildx.exe'),'build','--builder','default'])
        self.assertNotIn('--config',args);self.assertNotIn('--context',args)
        self.assertIn('--load',args);self.assertIn('--provenance=false',args);self.assertIn('--pull=false',args)
        self.assertEqual([args[i+1] for i,x in enumerate(args) if x=='--build-arg'],['TARGETARCH=amd64','TARGETOS=linux'])
        self.assertFalse(any(x in args for x in ('--push','--secret','--ssh','--cache-from','--cache-to')))
        labels=[args[i+1] for i,x in enumerate(args) if x=='--label']
        self.assertIn(m.stack.SOURCE_LABEL+'='+'a'*40,labels)
        self.assertIn(m.stack.RECIPE_LABEL+'='+m._WEB_RECIPE_SHA,labels)

    def test_all_roles_have_closed_source_recipe_and_fixed_platform_arguments(self):
        for role,(recipe,digest) in m._RECIPES.items():
            args=m._build_command(self.root/'buildx',self.root/'context',self.root,'a'*40,role,'compat-'+'b'*32)
            self.assertEqual(args[args.index('--file')+1],str(self.root/'context'/recipe))
            self.assertEqual(args[args.index('--platform')+1],'linux/amd64')
            labels=[args[i+1] for i,value in enumerate(args) if value=='--label']
            self.assertIn(m.stack.ROLE_LABEL+'='+role,labels)
            self.assertIn(m.stack.RECIPE_LABEL+'='+digest,labels)
            arguments=[args[i+1] for i,value in enumerate(args) if value=='--build-arg']
            if role in ('fixture','controller'):
                self.assertEqual(arguments,['RECIPE_SHA256='+digest,'SOURCE_SHA='+'a'*40])
        for role,builder in [('foreign','default'),('graph','remote'),('candidate','cloud-example')]:
            with self.assertRaises(m.proof.EvidenceError):
                m._build_command(self.root/'buildx',self.root,self.root,'a'*40,role,builder)

    def test_linux_plugin_location_does_not_authorize_wrong_bytes_or_writable_binary(self):
        plugin=self.root/'buildx';plugin.write_bytes(b'fixed synthetic plugin')
        with patch.object(m,'_host_linux',return_value=True):
            with self.assertRaisesRegex(m.proof.EvidenceError,'builder-unproven'):m._builder_plugin('docker',plugin)
            with patch.object(m,'_LINUX_PLUGIN_SHA',m.sha(plugin.read_bytes())),patch.object(m.os,'access',return_value=True):
                original=Path.stat
                def metadata(path,*args,**kwargs):
                    row=original(path,*args,**kwargs)
                    if path==plugin:
                        return os.stat_result((0o100755,*tuple(row)[1:]))
                    return row
                with patch.object(Path,'stat',metadata):self.assertEqual(m._builder_plugin('docker',plugin),plugin)
                def writable(path,*args,**kwargs):
                    row=original(path,*args,**kwargs)
                    return os.stat_result((0o100777,*tuple(row)[1:])) if path==plugin else row
                with patch.object(Path,'stat',writable),self.assertRaisesRegex(m.proof.EvidenceError,'builder-mode'):
                    m._builder_plugin('docker',plugin)

    def test_real_small_child_both_pipes_and_nonzero_preserved(self):
        value=m._build_capture([sys.executable,'-I','-S','-c',
            'import sys;sys.stdout.write("o"*100000);sys.stderr.write("e"*100000);sys.exit(7)'],
            m.common.scrubbed_env(),5,m._Deadline())
        self.assertEqual((value.returncode,len(value.stdout),len(value.stderr)),(7,100000,100000))

    def test_real_timeout_kills_reaps_once_without_iid_adoption(self):
        children=[];real=subprocess.Popen
        def launch(*args,**kwargs):
            child=real(*args,**kwargs);children.append(child);return child
        with patch.object(m.subprocess,'Popen',side_effect=launch):
            with self.assertRaisesRegex(m.proof.InfrastructureFailure,'build-unknown'):
                m._build_capture([sys.executable,'-I','-S','-c','import time;time.sleep(20)'],
                    m.common.scrubbed_env(),.05,m._Deadline())
        self.assertEqual(len(children),1);self.assertIsNotNone(children[0].poll())


def source_blobs():
    blobs={'main.go':b'package main','go.mod':b'module synthetic','go.sum':b'sum','.dockerignore':b'ignore'}
    recipes={role:(path, m.sha(('recipe '+role).encode())) for role,(path,_) in m._RECIPES.items()}
    blobs.update({path:('recipe '+role).encode() for role,(path,_) in recipes.items()})
    graph_ignore=recipes['graph'][0]+'.dockerignore';blobs[graph_ignore]=b'graph-ignore'
    blobs.update({'release/staging/graphstub/file'+str(i)+'.go':b'package graph' for i in range(12)})
    blobs.update({'release/compat/'+name+'.py':name.encode() for name in ('controller','sweep','proof')})
    return blobs,{'_RECIPES':recipes,'_IGNORE_SHA':m.sha(b'ignore'),'_GRAPH_IGNORE_SHA':m.sha(b'graph-ignore')}


class LinuxEnvironmentTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.root=Path(self.tmp.name).resolve();self.config=self.root/'config';self.config.mkdir()
        self.work=self.root/'work';self.work.mkdir()

    def test_private_path_excludes_ambient_helpers_and_inherited_overrides(self):
        # Model the hosted runner's system helper without requiring Linux or
        # reading the real host's system directories.
        system={Path('/usr/bin'),Path('/bin')};visited=[]
        absolute,directory,entries=Path.is_absolute,Path.is_dir,Path.iterdir
        def listing(path):
            visited.append(path)
            return iter([path/'docker-credential-ecr-login']) if path in system else entries(path)
        with patch.object(m,'_host_linux',return_value=True), \
             patch.object(Path,'is_absolute',lambda path:path in system or absolute(path)), \
             patch.object(Path,'is_dir',lambda path:path in system or directory(path)), \
             patch.object(Path,'iterdir',listing), \
             patch.dict(os.environ,{'PATH':'/usr/bin:/bin','DOCKER_HOST':'hostile','DOCKER_AUTH_CONFIG':'secret',
                                    'HTTPS_PROXY':'hostile','BUILDX_GIT_INFO':'true','BUILDX_GIT_LABELS':'true'}):
            env=m._build_environment(self.config,self.work)
        self.assertEqual(env,{'PATH':str(self.work),'DOCKER_CONFIG':str(self.config),'DOCKER_CONTEXT':'default',
                              'BUILDX_GIT_INFO':'false','BUILDX_GIT_LABELS':'false'})
        self.assertEqual(set(visited),{self.work})

    def test_private_work_helper_still_refuses(self):
        for name in ('docker-credential-ecr-login','DOCKER-CREDENTIAL-custom'):
            with self.subTest(name=name):
                helper=self.work/name;helper.write_bytes(b'not executed')
                try:
                    with patch.object(m,'_host_linux',return_value=True), \
                         self.assertRaisesRegex(m.proof.EvidenceError,'credential-helper-available'):
                        m._build_environment(self.config,self.work)
                finally:helper.unlink()

    def test_work_must_be_an_existing_absolute_directory(self):
        for work in (Path('relative'),self.root/'missing'):
            with self.subTest(work=work),patch.object(m,'_host_linux',return_value=True), \
                 self.assertRaisesRegex(m.proof.EvidenceError,'build-search-path'):
                m._build_environment(self.config,work)


class AdmissionRoundtripTests(unittest.TestCase):
    """Real exports/validators and mocked Git/Docker/build edges; no daemon."""
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup);self.root=Path(self.tmp.name).resolve()
        self.config=self.root/'config';self.config.mkdir();self.work=self.root/'work';self.work.mkdir()
        self.plugin=self.root/'buildx';self.plugin.write_bytes(b'plugin')
        self.binary=self.root/'docker';self.binary.write_bytes(b'not executed')
        self.candidate='b'*40;self.old='a'*40;self.previous=SimpleNamespace(sha=self.old,images={'web':'sha256:'+'6'*64})
        self.clock=Clock();self.deadline=m._Deadline(clock=self.clock);self.builds=[];self.calls=[];self.drift=None
        self.metadata_factory=lambda iid:{'containerimage.config.digest':iid}
        self.blobs,self.pins=source_blobs();self.rows={};self.images={role:'sha256:'+str(i+1)*64 for i,role in enumerate(m._RECIPES)}
        self.previous_ref=m.common.IMAGE_REPOSITORY['web']+'@'+self.previous.images['web']
        self.rows[self.previous_ref]=self.web(self.old,'sha256:'+'7'*64,m.sha(b'previous-recipe'))
        self.rows[self.previous_ref]['RepoDigests']=[self.previous_ref]
        for ref in (m.runtime.POSTGRES,m.runtime.REDIS):
            repo='postgres' if ref==m.runtime.POSTGRES else 'redis'
            self.rows[ref]={'Id':'sha256:'+'8'*64,'Os':'linux','Architecture':'amd64',
                            'RepoDigests':[repo+'@'+ref.split('@')[1]]}
        for role,image in self.images.items():
            recipe=self.pins['_RECIPES'][role][1]
            if role=='candidate':row=self.web(self.candidate,image,recipe);row['Config']['Labels'][m.stack.ROLE_LABEL]=role
            else:
                cfg={'Labels':{m.stack.SOURCE_LABEL:self.candidate,m.stack.RECIPE_LABEL:recipe,m.stack.ROLE_LABEL:role},
                     'User':'65532:65532','Env':[]}
                if role=='fixture':cfg.update(Entrypoint=['/compat/database.test'],WorkingDir='/src/internal/database')
                elif role=='controller':cfg.update(Entrypoint=['python3','-I','-B','/compat/controller.py'],WorkingDir='/compat')
                else:cfg.update(Entrypoint=['/graph-stub'])
                row={'Id':image,'Os':'linux','Architecture':'amd64','Config':cfg}
            self.rows[image]=row
        outer=self
        class Source:
            def __init__(inner,*args):inner.tree='c'*40;inner.candidate=outer.candidate
            def inventory(inner,*args):return {}
            def blobs(inner,*args):return outer.blobs
            def clean(inner):
                if outer.builds and outer.drift=='head':raise m.proof.EvidenceError('admission-head-changed')
            def git(inner,args,*unused):return b'previous-recipe' if args[0]=='cat-file' else b'c'*40+b'\n'
        # This fixture models the default backend with mocked build/daemon
        # edges. Mock its environment edge too: selecting that backend must
        # not call a Windows API when these tests run on a Linux host.
        patches=[(m,'_Source',Source),(m,'_builder_plugin',lambda *a:self.plugin),(m,'_PLUGIN_SHA',m.sha(b'plugin')),
                 (m,'_host_linux',lambda:False),(m,'_build_capture',self.capture),
                 (m,'_build_environment',self.environment)]
        patches += [(m,key,value) for key,value in self.pins.items()]
        for target,name,value in patches:
            active=patch.object(target,name,value);active.start();self.addCleanup(active.stop)

    def web(self,source,image,recipe):
        return {'Id':image,'Os':'linux','Architecture':'amd64','Config':{
            'Labels':{m.stack.SOURCE_LABEL:source,m.stack.RECIPE_LABEL:recipe,
                      'org.opencontainers.image.source':m._SOURCE_URL,'org.opencontainers.image.title':'rereply-release-web'},
            'Entrypoint':['./rereply'],'User':'rereply','WorkingDir':'/app','Env':[]}}

    def environment(self,config,work):
        self.assertTrue(config.is_relative_to(self.root));self.assertTrue(work.is_relative_to(self.root))
        return {'DOCKER_CONFIG':str(config),'DOCKER_CONTEXT':'default','PATH':str(self.root/'synthetic-bin'),
                'BUILDX_GIT_INFO':'false','BUILDX_GIT_LABELS':'false'}

    def capture(self,args,env,seconds,deadline,**kwargs):
        self.calls.append(args);self.assertIs(deadline,self.deadline)
        self.assertNotIn('DOCKER_AUTH_CONFIG',env);self.assertEqual(env['DOCKER_CONTEXT'],'default')
        self.assertEqual(env['BUILDX_GIT_INFO'],'false');self.assertEqual(env['BUILDX_GIT_LABELS'],'false')
        if args[0]==str(self.binary):
            op=args[5:7]
            if args[5]=='info':
                value={'ID':'synthetic-engine','OSType':'linux','Architecture':'amd64','ServerVersion':'29.7.2'}
                if self.builds and self.drift=='engine':value['ID']='changed'
            elif op==['image','pull']:
                self.clock.value+=2;return m.runtime.Capture(0,b'',b'')
            elif op==['image','inspect']:value=[self.rows[args[7]]]
            else:raise AssertionError('unexpected Docker operation')
            return m.runtime.Capture(0,json.dumps(value).encode(),b'')
        self.assertEqual(args[0],str(self.plugin));self.assertEqual(args[1],'build')
        work=Path(args[args.index('--iidfile')+1]).parent;role=work.name
        self.builds.append((role,seconds));self.clock.value+=100
        iid=self.images[role];(work/'image.id').write_text(iid+'\n')
        (work/'build-metadata.json').write_text(json.dumps(self.metadata_factory(iid)))
        if self.drift=='unknown':raise m.proof.InfrastructureFailure('admission-build-unknown')
        if self.drift=='context':(work/'context/go.mod').write_bytes(b'changed')
        if self.drift=='plugin':self.plugin.write_bytes(b'changed')
        if self.drift=='iid':(work/'image.id').write_text('sha256:'+'9'*64)
        if self.drift=='reserve':self.clock.value+=3601
        if self.drift=='label':self.rows[iid]['Config']['Labels'][m.stack.SOURCE_LABEL]='0'*40
        if self.drift=='false':return m.runtime.Capture(False,b'',b'')
        if self.drift=='controller-failure' and role=='controller':return m.runtime.Capture(3,b'',b'')
        return m.runtime.Capture(3 if self.drift=='nonzero' else 0,b'build output',b'')

    def admit(self):
        return m._admit(self.root,self.previous,self.candidate,str(self.binary),self.config,self.work,self.deadline)

    def test_complete_four_builds_same_source_and_monotonic_shared_cap(self):
        result=self.admit()
        self.assertIs(result.seal,m._SEAL)
        self.assertEqual([x[0] for x in self.builds],['graph','controller','fixture','candidate'])
        self.assertEqual([x[1] for x in self.builds],[3594,3494,3394,3294])
        self.assertEqual(result.previous.source_sha,self.old)
        for binding in (result.graph,result.controller,result.fixture,result.candidate):
            self.assertEqual(binding.source_sha,self.candidate)
        self.assertFalse(result.receipt['release_attestation']);self.assertTrue(result.receipt['cleanup_complete'])
        pulls=[args[-1] for args in self.calls if args[5:7]==['image','pull']]
        self.assertEqual(pulls,[self.previous_ref,m.runtime.POSTGRES,m.runtime.REDIS])
        with self.assertRaises(m.proof.EvidenceError):self.admit()
        self.assertEqual(len(self.builds),4)

    def test_mock_admission_never_uses_native_windows_environment(self):
        import ctypes
        with patch.object(ctypes,'WinDLL',side_effect=AttributeError('native API unavailable'),create=True) as native:
            result=self.admit()
        native.assert_not_called()
        self.assertIs(result.seal,m._SEAL)
        self.assertEqual([role for role,_ in self.builds],['graph','controller','fixture','candidate'])

    def test_partial_failure_never_builds_later_roles_or_retries(self):
        self.drift='controller-failure'
        with self.assertRaisesRegex(m.proof.EvidenceError,'build-failed') as raised:self.admit()
        self.assertIs(type(raised.exception),m._BuildFailure)
        public=m._BuildFailure._public(raised.exception)
        self.assertEqual((public['role'],public['exit_code'],public['cleanup_complete']),('controller',3,True))
        self.assertEqual((public['stdout_bytes'],public['stderr_bytes']),(0,0))
        self.assertEqual(public['stdout_sha256'],hashlib.sha256(b'').hexdigest())
        self.assertEqual(public['families'],['unknown'])
        with self.assertRaises(m.proof.EvidenceError):self.admit()
        self.assertEqual([x[0] for x in self.builds],['graph','controller'])
        result=json.loads((self.work/('candidate-'+self.candidate)/'result.json').read_bytes())
        self.assertEqual(result['status'],'REFUSED_NO_RETRY_OR_IMAGE_ADOPTION')
        self.assertNotIn('candidate',result['roles'])

    def test_containerd_manifest_iid_builds_and_inspects_all_four_roles(self):
        # Shape observed from the pinned Buildx/Engine pair; config key absent.
        self.metadata_factory=lambda iid:{'containerimage.digest':iid,
            'containerimage.descriptor':{'mediaType':'application/vnd.oci.image.manifest.v1+json',
                'digest':iid,'size':1048,'platform':{'architecture':'amd64','os':'linux'}}}
        result=self.admit()
        self.assertIs(result.seal,m._SEAL)
        self.assertEqual([x[0] for x in self.builds],['graph','controller','fixture','candidate'])
        for iid in self.images.values():
            self.assertEqual(sum(args[5:8]==['image','inspect',iid] for args in self.calls),2)

    def test_config_key_takes_precedence_over_different_manifest_digest(self):
        self.metadata_factory=lambda iid:{'containerimage.config.digest':iid,
                                          'containerimage.digest':'sha256:'+'9'*64}
        self.assertIs(self.admit().seal,m._SEAL)

    def test_present_bad_config_never_falls_back_to_matching_manifest(self):
        for bad in (None,False,'','sha256:'+'9'*64,[],{}):
            child=AdmissionRoundtripTests('test_complete_four_builds_same_source_and_monotonic_shared_cap');child.setUp()
            try:
                child.metadata_factory=lambda iid:{'containerimage.config.digest':bad,'containerimage.digest':iid}
                with self.subTest(bad=bad),self.assertRaisesRegex(m.proof.EvidenceError,'admission-iid-unbound'):
                    child.admit()
                self.assertEqual([x[0] for x in child.builds],['graph'])
                self.assertFalse(any(args[5:8]==['image','inspect',child.images['graph']] for args in child.calls))
            finally:child.doCleanups()

    def test_absent_or_wrong_manifest_identity_refuses(self):
        for metadata in ({},[],None,{'containerimage.digest':None},
                         {'containerimage.digest':'sha256:'+'9'*64}):
            child=AdmissionRoundtripTests('test_complete_four_builds_same_source_and_monotonic_shared_cap');child.setUp()
            try:
                child.metadata_factory=lambda iid:metadata
                with self.subTest(metadata=metadata),self.assertRaisesRegex(m.proof.EvidenceError,'admission-iid-unbound'):
                    child.admit()
                self.assertEqual([x[0] for x in child.builds],['graph'])
            finally:child.doCleanups()

    def test_manifest_identity_still_requires_loaded_image_and_source_binding(self):
        for field in ('Id','source'):
            child=AdmissionRoundtripTests('test_complete_four_builds_same_source_and_monotonic_shared_cap');child.setUp()
            try:
                child.metadata_factory=lambda iid:{'containerimage.digest':iid}
                row=child.rows[child.images['graph']]
                if field=='Id':row['Id']='sha256:'+'9'*64
                else:row['Config']['Labels'][m.stack.SOURCE_LABEL]='0'*40
                with self.subTest(field=field),self.assertRaises(m.proof.EvidenceError):child.admit()
                self.assertEqual([x[0] for x in child.builds],['graph'])
            finally:child.doCleanups()

    def test_unknown_never_adopts_existing_valid_iid_or_retries(self):
        self.drift='unknown'
        with self.assertRaisesRegex(m.proof.InfrastructureFailure,'unknown'):self.admit()
        with self.assertRaises(m.proof.EvidenceError):self.admit()
        self.assertEqual(len(self.builds),1)
        result=json.loads((self.work/('candidate-'+self.candidate)/'result.json').read_bytes())
        self.assertEqual(result['failure_code'],'admission-build-unknown')
        self.assertNotIn('image_id',result['roles']['graph'])

    def test_tamper_nonzero_and_late_completion_refuse(self):
        # Each subcase is a separate fresh attempt with its own source context.
        for drift in ('nonzero','context','plugin','iid','label','false','head','engine','reserve'):
            child=AdmissionRoundtripTests('test_complete_four_builds_same_source_and_monotonic_shared_cap');child.setUp()
            try:
                child.drift=drift
                with self.subTest(drift=drift),self.assertRaises((m.proof.EvidenceError,m.proof.InfrastructureFailure)):
                    child.admit()
            finally:child.doCleanups()

    def test_raw_previous_digest_required_and_historical_directory_is_not_evidence(self):
        for bad in ('latest',self.previous_ref,False):
            self.previous.images['web']=bad
            with self.assertRaisesRegex(m.proof.EvidenceError,'previous-invalid'):self.admit()
        self.assertEqual(self.calls,[])
        self.previous.images['web']='sha256:'+'6'*64
        (self.work/'graph-build.json').write_text('{}')
        with self.assertRaises(m.proof.EvidenceError):self.admit()
        self.assertEqual(self.builds,[])

    def test_linux_factory_rechecks_backend_and_cleans_before_admission(self):
        outer=self;objects=[]
        class Backend:
            def __init__(inner,*args):
                inner.closed=False;inner.name='compat-'+'9'*32;inner.checks=0;objects.append(inner)
            def start(inner):outer.clock.value+=50
            def check(inner):inner.checks+=1;outer.clock.value+=1
            def close(inner):inner.closed=True;outer.clock.value+=5
            def summary(inner):return {'closed':inner.closed}
        env={'DOCKER_CONTEXT':'default','BUILDX_GIT_INFO':'false','BUILDX_GIT_LABELS':'false'}
        with patch.object(m,'_host_linux',return_value=True),patch.object(m,'_LinuxBuilder',Backend), \
             patch.object(m,'_LINUX_PLUGIN_SHA',m.sha(b'plugin')),patch.object(m,'_build_environment',return_value=env):
            result=self.admit()
        self.assertTrue(objects[0].closed);self.assertGreaterEqual(objects[0].checks,13)
        self.assertTrue(result.receipt['cleanup_complete']);self.assertLess(self.builds[0][1],3544)
        self.assertTrue(all(args[3]==objects[0].name for args in self.calls if args[0]==str(self.plugin)))

    def test_linux_cleanup_refusal_suppresses_all_completed_builds(self):
        class Backend:
            def __init__(inner,*args):inner.closed=False;inner.name='compat-'+'9'*32
            def start(inner):pass
            def check(inner):pass
            def close(inner):raise m.proof.InfrastructureFailure('admission-builder-ownership-unresolved')
            def summary(inner):return {'closed':False,'acknowledged_container_id':'d'*64}
        env={'DOCKER_CONTEXT':'default','BUILDX_GIT_INFO':'false','BUILDX_GIT_LABELS':'false'}
        with patch.object(m,'_host_linux',return_value=True),patch.object(m,'_LinuxBuilder',Backend), \
             patch.object(m,'_LINUX_PLUGIN_SHA',m.sha(b'plugin')),patch.object(m,'_build_environment',return_value=env):
            with self.assertRaisesRegex(m.proof.InfrastructureFailure,'ownership-unresolved'):self.admit()
        self.assertEqual(len(self.builds),4)
        result=json.loads((self.work/('candidate-'+self.candidate)/'result.json').read_bytes())
        self.assertFalse(result['cleanup_complete']);self.assertEqual(result['status'],'REFUSED_NO_RETRY_OR_IMAGE_ADOPTION')


    def test_cleanup_refusal_retains_original_cause_without_self_cycle_or_retry(self):
        for mode in ('distinct','same','cleanup-only'):
            child=AdmissionRoundtripTests('test_complete_four_builds_same_source_and_monotonic_shared_cap');child.setUp()
            try:
                primary=m.proof.EvidenceError('admission-builder-bootstrap')
                cleanup=primary if mode=='same' else m.proof.InfrastructureFailure('admission-builder-ownership-unresolved')
                events=[]
                class Backend:
                    def __init__(inner,*args):inner.closed=False;inner.name='compat-'+'9'*32
                    def start(inner):
                        events.append('start')
                        if mode!='cleanup-only':raise primary
                    def check(inner):pass
                    def close(inner):events.append('close');raise cleanup
                    def summary(inner):return {'closed':False}
                with self.subTest(mode=mode),patch.object(m,'_host_linux',return_value=True), \
                     patch.object(m,'_LinuxBuilder',Backend),patch.object(m,'_LINUX_PLUGIN_SHA',m.sha(b'plugin')):
                    with self.assertRaises((m.proof.EvidenceError,m.proof.InfrastructureFailure)) as raised:
                        child.admit()
                    self.assertIs(raised.exception,cleanup)
                    self.assertIs(cleanup.__cause__,primary if mode=='distinct' else None)
                    with self.assertRaises(m.proof.EvidenceError):child.admit()
                self.assertEqual(events,['start','close'])
                self.assertEqual(len(child.builds),4 if mode=='cleanup-only' else 0)
                result=json.loads((child.work/('candidate-'+child.candidate)/'result.json').read_bytes())
                self.assertEqual(result['status'],'REFUSED_NO_RETRY_OR_IMAGE_ADOPTION')
                self.assertFalse(result['cleanup_complete'])
                self.assertNotIn('cause',result)
            finally:child.doCleanups()


    def test_nonzero_build_diagnostic_survives_actual_cleanup_refusal(self):
        self.drift='nonzero';events=[]
        class Backend:
            def __init__(inner,*args):inner.closed=False;inner.name='compat-'+'9'*32
            def start(inner):events.append('start')
            def check(inner):pass
            def close(inner):events.append('close');raise m.proof.InfrastructureFailure('admission-builder-ownership-unresolved')
            def summary(inner):return {'closed':False}
        with patch.object(m,'_host_linux',return_value=True),patch.object(m,'_LinuxBuilder',Backend), \
             patch.object(m,'_LINUX_PLUGIN_SHA',m.sha(b'plugin')):
            with self.assertRaises(m.proof.InfrastructureFailure) as raised:self.admit()
            with self.assertRaises(m.proof.EvidenceError):self.admit()
        cause=raised.exception.__cause__
        self.assertIs(type(cause),m._BuildFailure)
        self.assertEqual(cause.args,('admission-build-failed',))
        public=m._BuildFailure._public(cause)
        self.assertEqual((public['role'],public['exit_code'],public['cleanup_complete']),('graph',3,False))
        self.assertEqual((public['stdout_bytes'],public['stdout_sha256']),(12,hashlib.sha256(b'build output').hexdigest()))
        self.assertEqual(events,['start','close']);self.assertEqual(len(self.builds),1)


class BuildDiagnosticTests(unittest.TestCase):
    def test_wording_categories_publish_only_measured_primitives(self):
        examples={'compiler':b'/secret/file.go:1:2: undefined: privateIdentifier',
            'resource':b'private disk: No space left on device', 'signal':b'private binary: signal: killed',
            'network':b'private URL: dial tcp: secret.example: no such host',
            'registry':b'private registry: toomanyrequests: private-token',
            'package':b'npm ERR! private-token /private/path',
            'buildkit':b'ERROR: failed to solve: private SQL text',
            'context':b'failed to calculate checksum of private key'}
        for family,raw in examples.items():
            with self.subTest(family=family):
                error=m._BuildFailure('fixture',m.runtime.Capture(17,b'private stdout',raw))
                value=m._BuildFailure._public(error)
                self.assertEqual(error.args,('admission-build-failed',))
                self.assertEqual(value['families'],[family]);self.assertIsNone(value['cleanup_complete'])
                self.assertEqual((value['role'],value['exit_code']),('fixture',17))
                for prefix,stream in (('stdout',b'private stdout'),('stderr',raw)):
                    self.assertEqual(value[prefix+'_bytes'],len(stream))
                    self.assertEqual(value[prefix+'_sha256'],hashlib.sha256(stream).hexdigest())
                public=json.dumps(value)
                for private in ('private','secret','SQL','Identifier','example','token'):
                    self.assertNotIn(private,public)
                self.assertNotIn('Capture',repr(error))
                self.assertLess(len(public),1024)
        value=m._BuildFailure._public(m._BuildFailure('graph',m.runtime.Capture(137,b'signal: killed',b'')))
        self.assertEqual(value['families'],['signal'])  # Never infer OOM from killed/137.

    def test_first_candidate_vertex_binds_apt_fetch_to_its_own_instruction(self):
        stderr = (b'#41 [builder 8/9] RUN go build secret\n'
                  b'#42 [stage-3  4/14] RUN private apt invocation\n'
                  b'#41 8.8 E: Failed to fetch http://private/a_0.deb  401 other\n'
                  b'#42 9.1 Ign:1 http://private misleading\n'
                  b'#42 9.2 E: Failed to fetch https://private/pool/liba+1_0%3a1_amd64.deb  503  secret reply\n'
                  b'#41 CANCELED\n#42 ERROR: process private did not complete successfully: exit code: 100\n'
                  b'#41 ERROR: more secret text\n')
        error = m._BuildFailure('candidate', m.runtime.Capture(1,b'',stderr))
        value = m._BuildFailure._public(error)
        self.assertEqual(value['first_error_vertex'], {'stage':'stage-3','step':4,'of':14,'instruction':'RUN',
            'apt_fetch':{'http_status':503,'package_name_sha256':hashlib.sha256(b'liba+1').hexdigest()}})
        self.assertEqual(value['stderr_sha256'],hashlib.sha256(stderr).hexdigest())
        self.assertLessEqual(len(m.common.canonical_file_bytes(value)), 1024)
        for text in ('private','secret','liba+1','go build'):
            self.assertNotIn(text, json.dumps(value))
        self.assertNotIn('first_error_vertex',m._BuildFailure._public(m._BuildFailure('fixture',m.runtime.Capture(1,b'',stderr))))

    def test_candidate_frames_never_guess_a_missing_vertex_or_splice_stage_output(self):
        header = b'#2 [frontend-builder 4/6] RUN PRIVATE\n'
        error = b'#2 ERROR: process private\n'
        for stderr in (header+b'#2 0.201 #2 ERROR: crafted\n', header+b'#2 CANCELED\n',
                       b'#2 ERROR: first missing header\n'+header+error, header+b'#3 ERROR: unrelated\n'+error,
                       header+b'#2 [builder 8/9] RUN other\n'+error, b'#2 [secret 4/6] RUN cmd\n'+error):
            self.assertIsNone(m._candidate_vertex(stderr))
        vertex = m._candidate_vertex(header+b'#2 0.1 npm error private\n#2 ERROR: private\n')
        self.assertEqual(m._public_vertex(vertex),{'stage':'frontend-builder','step':4,'of':6,'instruction':'RUN'})
        for altered in (('private',*vertex[1:]),(*vertex[:1],True,*vertex[2:]),
                        (*vertex[:4],False,401,None),(*vertex[:4],True,'private',None),(*vertex[:4],True,501,'secret')):
            self.assertIsNone(m._public_vertex(altered))

    def test_color_cancellation_retries_and_other_failures_remain_distinct(self):
        import cli
        header = b'#2 [stage-3  4/14] RUN package installation\n#3 [builder 8/9] RUN compilation\n'
        irrelevant = (b'#2 2.1 Ign:1 http://private 404\n'
                      b'#2 2.3 E: Failed to fetch http://private/protected_1.deb  503 transient\n'
                      b'#2 ERROR: rpc error: code = Canceled desc = context canceled\n')
        stderr = header+irrelevant+b'#3 2.4 PRIVATE.go:2:3: undefined: PRIVATE\n#3 ERROR: compiler failed\n'
        expected = {'stage':'builder','step':8,'of':9,'instruction':'RUN'}
        self.assertEqual(m._public_vertex(m._candidate_vertex(stderr)),expected)
        self.assertIsNone(m._candidate_vertex(header+irrelevant))
        error = m._BuildFailure('candidate',m.runtime.Capture(1,b'',stderr))
        report = json.loads(cli._build_failure_diagnostic(error).split(': ',1)[1])
        self.assertEqual(report['first_error_vertex'],expected)
        self.assertEqual(report['families'],['compiler','package'])
        self.assertEqual(report['stderr_sha256'],hashlib.sha256(stderr).hexdigest())
        self.assertNotIn('PRIVATE',json.dumps(report))
        colored = (b'\x1b[1;34m#2 [stage-3  4/14]\x1b[0m RUN secret\n'
                   b'#2 2.5 \x1b[31mE:\x1b[0m Failed to fetch https://secret/pool/aa_1.deb  403 text\n'
                   b'\x1b[31m#2 ERROR: \x1b[0mprivate text\n')
        verdict = m._public_vertex(m._candidate_vertex(colored))
        self.assertEqual(verdict['apt_fetch'],{'http_status':403,'package_name_sha256':hashlib.sha256(b'aa').hexdigest()})
        self.assertIsNone(m._candidate_vertex(colored.replace(b'\x1b[31m#2 ERROR:',b'\x1b[2K#2 ERROR:')))
        # An unrecognized response supplies no HTTP code or package-name hash.
        output = header+b'#2 1.2 E: Failed to fetch https://secret/pool/data?query=999  HTTP unknown\n#2 ERROR: failed\n'
        self.assertEqual(m._public_vertex(m._candidate_vertex(output))['apt_fetch'],
                         {'http_status':None,'package_name_sha256':None})

    def test_normal_compat_run_prints_the_vertex_and_does_not_upload_a_measurement(self):
        import contextlib
        import io
        import cli
        import test_cli
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp).resolve()
            # Execution is mocked, but CLI admission still requires regular tool files.
            tool = root / "unused-tool"
            tool.touch()
            env = dict(test_cli.environment(), RUNNER_TEMP=str(root), COMPAT_DOCKER_BIN=str(tool),
                       COMPAT_BUILDX_BIN=str(tool), COMPAT_GIT_BIN=str(tool))
            ctx = cli.context(env)
            (root/'compat-input').mkdir()
            (root/'compat-input/resolution.json').write_bytes(cli.canonical(test_cli.snapshot(ctx)))
            error = m._BuildFailure('candidate', m.runtime.Capture(23,b'',b'#5 [builder 8/9] RUN SECRET\n#5 ERROR: SECRET\n'))
            error._finish_cleanup(True)
            stderr = io.StringIO()
            with patch.dict(os.environ,env,clear=True), patch.object(cli,'_client'), patch.object(cli,'execute',side_effect=error), \
                    contextlib.redirect_stderr(stderr):
                self.assertEqual(cli.main(['run']),1)
            lines = [line for line in stderr.getvalue().splitlines() if line.startswith('compatibility-build-diagnostic: ')]
            self.assertEqual(len(lines),1)
            report=json.loads(lines[0].split(': ',1)[1])
            self.assertNotIn('SECRET',stderr.getvalue())
            self.assertEqual(report['exit_code'],23)
            self.assertEqual(report['first_error_vertex'],{'stage':'builder','step':8,'of':9,'instruction':'RUN'})
            self.assertEqual(list((root/('compat-run-'+ctx.suffix)/'public').iterdir()),[])

    def test_multiple_wording_flags_unknown_and_no_cross_stream_splicing(self):
        error=m._BuildFailure('candidate',m.runtime.Capture(-9,b'no such host',b'failed to solve: npm error private'))
        value=m._BuildFailure._public(error)
        self.assertEqual(value['families'],['buildkit','network','package'])
        self.assertEqual(value['exit_code'],-9)
        for out,err in ((b'/private/path token sql',b'unknown compiler reason'),(b'no such ',b'host')):
            value=m._BuildFailure._public(m._BuildFailure('graph',m.runtime.Capture(1,out,err)))
            self.assertEqual(value['families'],['unknown'])

    def test_invalid_constructor_and_tampered_slots_never_emit(self):
        class Hostile(str):
            def __str__(self):raise AssertionError('private text')
            def __hash__(self):raise AssertionError('private hash')
        for role,capture in ((Hostile('graph'),m.runtime.Capture(1,b'',b'')),('foreign',m.runtime.Capture(1,b'',b'')),
                ('graph',m.runtime.Capture(0,b'',b'')),('graph',m.runtime.Capture(True,b'',b'')),
                ('graph',m.runtime.Capture(2**32,b'',b'')),('graph',m.runtime.Capture(1,b'x'*(16*m.runtime.MIB+1),b'')),
                ('graph',m.runtime.Capture(1,Hostile('private'),b'')),('graph',object())):
            self.assertIsNone(m._BuildFailure._public(m._BuildFailure(role,capture)))
        good=m._BuildFailure('graph',m.runtime.Capture(1,b'private',b'no such host'))
        original=good._snapshot
        for index,bad in ((0,Hostile('graph')),(0,'private'),(1,False),(1,0),(1,2**40),
                (2,False),(2,-1),(2,16*m.runtime.MIB+1),(3,'private'),(3,Hostile('a'*64)),
                (4,-1),(5,'A'*64),(6,('private',)),(6,('network','network')),
                (6,('unknown','network')),(6,[]),(6,(Hostile('network'),))):
            changed=list(original);changed[index]=bad;good._snapshot=tuple(changed)
            self.assertIsNone(m._BuildFailure._public(good))
        good._snapshot=original;good._cleanup_complete='private'
        self.assertIsNone(m._BuildFailure._public(good))
        self.assertIsNone(m._BuildFailure._public(m._BuildFailure.__new__(m._BuildFailure)))
        class Foreign(m._BuildFailure):pass
        self.assertIsNone(m._BuildFailure._public(Foreign('graph',m.runtime.Capture(1,b'',b''))))


class LinuxWorld:
    """Mock daemon plus actual private node metadata. Never executes Docker."""
    def __init__(self,root,clock):
        self.root,self.clock=root,clock;self.calls=[];self.volume=None;self.container=None;self.mode=None
        self.image={'Id':'sha256:'+'f'*64,'Os':'linux','Architecture':'amd64',
                    'RepoDigests':['moby/buildkit@'+m._BUILDKIT.split('@')[1]],
                    'Config':{'Entrypoint':['buildkitd'],'Env':['PATH=/usr/bin'],'Labels':{'pinned':'image'}}}
        self.builder=None

    def result(self,value=None,code=0,raw=None):
        return m.runtime.Capture(code,raw if raw is not None else json.dumps(value).encode(),b'')

    def capture(self,argv,env,seconds,deadline,**kwargs):
        self.calls.append(list(argv));self.clock.value+=.1;b=self.builder
        if argv[0]==str(b.plugin):
            if argv[1]=='create':
                row={'Name':b.name,'Driver':'docker-container','Dynamic':False,'Nodes':[{
                    'Name':b.node,'Endpoint':'unix:///var/run/docker.sock','Platforms':None,
                    'DriverOpts':{'image':m._BUILDKIT,'restart-policy':'no','provenance-add-gha':'false'},
                    'Flags':list(m._BUILDER_METADATA_FLAGS),'Files':None}]}
                target=b.build_config/'buildx/instances'/b.name;target.parent.mkdir(parents=True);target.write_text(json.dumps(row))
                if self.mode=='delete-before-bootstrap':self.container=None
                return self.result(raw=b.name.encode()+b'\n')
            assert argv[1:3]==['inspect','--bootstrap']
            if self.mode=='bootstrap-fail':return self.result(code=1,raw=b'')
            if self.mode=='oom-unsupported':self.container['HostConfig']['OomKillDisable']=None
            self.container['State']={'Running':True,'StartedAt':'2026-10-11T01:00:00Z'}
            return self.result(raw=b'not a proof')
        args=argv[5:];op=args[:2]
        if self.mode=='list-fail' and op==['container','ls']:return self.result(code=1,raw=b'')
        if op==['container','ls']:
            return self.result(raw=(json.dumps(self.container['Id']).encode()+b'\n') if self.container else b'')
        if op==['volume','ls']:return self.result(raw=(json.dumps(self.volume['Name']).encode()+b'\n') if self.volume else b'')
        if op==['image','pull']:return self.result(raw=b'pulled')
        if op==['image','inspect']:return self.result([self.image])
        stamp=m.datetime.datetime.now(m.datetime.timezone.utc).replace(microsecond=0).isoformat().replace('+00:00','Z')
        if op==['volume','create']:
            self.volume={'Name':b.volume,'Driver':'local','Scope':'local','Labels':dict(b.labels),'Options':None,'CreatedAt':stamp}
            return self.result(raw=b'wrong\n' if self.mode=='volume-ambiguous' else b.volume.encode()+b'\n')
        if op==['volume','inspect']:return self.result([self.volume] if self.volume else [],code=0 if self.volume else 1)
        if op==['container','create']:
            self.container={'Id':'d'*64,'Name':'/'+b.container,'Image':self.image['Id'],'Created':stamp,
                'Config':{'Image':m._BUILDKIT,'Labels':{**self.image['Config']['Labels'],**b.labels},
                          'Entrypoint':['buildkitd'],'Cmd':['--debug'],'Env':['PATH=/usr/bin']},
                'HostConfig':{'Privileged':True,'Init':True,'NetworkMode':'bridge',
                              'OomKillDisable':False,
                              'RestartPolicy':{'Name':'no','MaximumRetryCount':0}},
                'Mounts':[{'Type':'volume','Name':b.volume,'Destination':'/var/lib/buildkit','RW':True}],
                'RestartCount':0,'State':{'Running':False,'StartedAt':'0001-01-01T00:00:00Z'}}
            return self.result(raw=b'wrong\n' if self.mode=='container-ambiguous' else b'd'*64+b'\n')
        if op==['container','inspect']:
            if not self.container or self.container['Id']!=args[2]:return self.result(code=1,raw=b'')
            return self.result([self.container])
        if op==['container','stop']:
            assert args[-1]==self.container['Id'];self.container['State']['Running']=False
            return self.result(raw=args[-1].encode()+b'\n')
        if op==['container','rm']:
            assert args[2]==self.container['Id'];self.container=None
            return self.result(raw=args[2].encode()+b'\n')
        if op==['volume','rm']:
            assert args[2]==self.volume['Name'];self.volume=None
            return self.result(raw=args[2].encode()+b'\n')
        raise AssertionError('unexpected fixed operation '+repr(args))


class LinuxBuilderTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup);self.root=Path(self.tmp.name).resolve()
        self.config=self.root/'config';self.config.mkdir();self.build_config=self.root/'build-config';self.build_config.mkdir()
        self.clock=Clock();self.deadline=m._Deadline(clock=self.clock);self.world=LinuxWorld(self.root,self.clock)
        self.b=m._LinuxBuilder(str(self.root/'docker'),self.config,self.root/'buildx',self.build_config,self.root,'a'*40,self.deadline)
        self.world.builder=self.b
        for name,value in [('_build_capture',self.world.capture),('_build_environment',lambda *args:{'synthetic':'only'})]:
            active=patch.object(m,name,value);active.start();self.addCleanup(active.stop)

    def test_owned_create_bootstrap_metadata_and_exact_cleanup(self):
        self.b.start();self.b.check();self.b.close()
        self.assertTrue(self.b.closed);self.assertIsNone(self.world.container);self.assertIsNone(self.world.volume)
        calls=self.world.calls;ops=[call[5:7] for call in calls if call[0]==self.b.binary]
        self.assertEqual(ops.count(['container','create']),1);self.assertEqual(ops.count(['volume','create']),1)
        self.assertEqual(ops.count(['container','rm']),1);self.assertEqual(ops.count(['volume','rm']),1)
        stop=next(call for call in calls if call[5:7]==['container','stop'])
        self.assertEqual(stop[5:],['container','stop','--timeout','10','d'*64])
        self.assertFalse(any('--force' in call or '--gpus' in call or '--publish' in call for call in calls))
        create=next(call for call in calls if call[5:7]==['container','create'])
        self.assertIn(m._BUILDKIT,create);self.assertEqual(create[-1],'--debug')
        self.assertEqual(len([call for call in calls if call[0]==str(self.b.plugin)]),2)

    def test_kernel_unsupported_oom_false_to_null_allows_owned_start_and_cleanup(self):
        self.world.mode='oom-unsupported'
        self.b.start();self.b.check()
        self.assertIsNone(self.b.container_row['HostConfig']['OomKillDisable'])
        self.world.container['HostConfig']['OomKillDisable']=False
        self.b.check()
        self.assertIsNone(self.b.container_row['HostConfig']['OomKillDisable'])
        self.b.close()
        self.assertTrue(self.b.closed);self.assertIsNone(self.world.container);self.assertIsNone(self.world.volume)
        self.assertEqual(sum(call[5:7]==['container','create'] for call in self.world.calls),1)
        self.assertEqual(sum(call[5:7]==['container','stop'] for call in self.world.calls),1)
        self.assertEqual(sum(call[5:7]==['container','rm'] for call in self.world.calls),1)

    def test_oom_true_and_foreign_types_refuse_even_before_snapshot_binding(self):
        self.b.start();bound=self.b.container_row
        for value in (True,0,1,'false','private-value',[],{}):
            for initial in (False,True):
                self.b.container_row=None if initial else bound
                self.world.container['HostConfig']['OomKillDisable']=value
                with self.subTest(value=value,initial=initial),self.assertRaisesRegex(m.proof.EvidenceError,'admission-builder-container$'):
                    self.b._container()
        self.b.container_row=bound
        before=len(self.world.calls)
        with self.assertRaises(m.proof.EvidenceError):self.b.close()
        self.assertFalse(any('stop' in call or 'rm' in call for call in self.world.calls[before:]))
        self.world.container['HostConfig']['OomKillDisable']=False;self.b.close()

    def test_oom_normalization_keeps_key_presence_and_other_host_fields_exact(self):
        import copy
        self.b.start();bound=copy.deepcopy(self.b.container_row);original=copy.deepcopy(self.world.container)
        cases=(
            lambda: self.world.container['HostConfig'].pop('OomKillDisable'),
            lambda: self.b.container_row['HostConfig'].pop('OomKillDisable'),
            lambda: self.world.container['HostConfig'].update(Unexpected=None),
            lambda: self.world.container['HostConfig'].update(Memory=1024),
        )
        for index,change in enumerate(cases):
            self.b.container_row=copy.deepcopy(bound);self.world.container=copy.deepcopy(original)
            self.world.container['HostConfig']['OomKillDisable']=None;change()
            before=len(self.world.calls)
            with self.subTest(case=index),self.assertRaisesRegex(m.proof.EvidenceError,'container-changed'):self.b.check()
            with self.assertRaisesRegex(m.proof.EvidenceError,'container-changed'):self.b.close()
            self.assertFalse(any('stop' in call or 'rm' in call for call in self.world.calls[before:]))
        self.b.container_row=bound;self.world.container=original;self.b.close()

    def test_absence_command_failure_is_not_absence_authority(self):
        self.world.mode='list-fail'
        with self.assertRaises(m.proof.InfrastructureFailure):self.b.start()
        self.assertFalse(self.b.volume_attempted);self.assertFalse(self.b.container_attempted)

    def test_existing_name_refuses_without_adoption_or_mutation(self):
        self.world.container={'Id':'1'*64}
        with self.assertRaisesRegex(m.proof.EvidenceError,'already-exists'):self.b.start()
        self.assertFalse(self.b.volume_attempted)
        self.assertFalse(any('create' in call or 'rm' in call for call in self.world.calls))

    def test_unknown_volume_creation_never_guesses_cleanup_identity(self):
        self.world.mode='volume-ambiguous'
        with self.assertRaisesRegex(m.proof.EvidenceError,'mutation-unbound'):self.b.start()
        with self.assertRaisesRegex(m.proof.InfrastructureFailure,'ownership-unresolved'):self.b.close()
        self.assertIsNotNone(self.world.volume);self.assertFalse(self.b.container_attempted)
        self.assertFalse(any('rm' in call for call in self.world.calls))

    def test_unknown_container_creation_never_guesses_cleanup_identity(self):
        self.world.mode='container-ambiguous'
        with self.assertRaisesRegex(m.proof.EvidenceError,'mutation-unbound'):self.b.start()
        with self.assertRaisesRegex(m.proof.InfrastructureFailure,'ownership-unresolved'):self.b.close()
        self.assertIsNotNone(self.world.container);self.assertFalse(any('rm' in call for call in self.world.calls))

    def test_deleted_before_bootstrap_refuses_before_driver_implicit_create(self):
        self.world.mode='delete-before-bootstrap'
        with self.assertRaises(m.proof.InfrastructureFailure):self.b.start()
        self.assertFalse(any('--bootstrap' in call for call in self.world.calls))

    def test_deleted_or_replaced_before_build_never_recreates(self):
        self.b.start();before=len(self.world.calls);self.world.container['Id']='e'*64
        with self.assertRaises(m.proof.InfrastructureFailure):self.b.check()
        with self.assertRaises(m.proof.InfrastructureFailure):self.b.close()
        self.assertFalse(any('create' in call or 'rm' in call for call in self.world.calls[before:]))

    def test_bound_wrong_source_image_mount_or_restart_refuses(self):
        self.b.start()
        import copy
        original=copy.deepcopy(self.world.container)
        changes=[lambda row:row['Config']['Labels'].update({m.stack.SOURCE_LABEL:'f'*40}),
                 lambda row:row.update(Image='sha256:'+'0'*64),
                 lambda row:row['Mounts'][0].update(Name='foreign'),
                 lambda row:row['State'].update(StartedAt='2026-10-11T02:00:00Z'),
                 lambda row:row['HostConfig'].update(PortBindings={'1/tcp':[{'HostPort':'1'}]})]
        for change in changes:
            self.world.container=copy.deepcopy(original);change(self.world.container)
            with self.assertRaises(m.proof.EvidenceError):self.b.check()
        self.world.container=original;self.b.close()

    def test_metadata_foreign_node_driver_or_flags_refuse(self):
        self.b.start();path=self.build_config/'buildx/instances'/self.b.name;original=json.loads(path.read_bytes())
        import copy
        for mutate in [lambda row:row.update(Driver='remote'),lambda row:row['Nodes'][0].update(Endpoint='tcp://foreign'),
                       lambda row:row['Nodes'][0].update(Flags=['--debug']),lambda row:row['Nodes'][0].update(Files={'arbitrary':'AA=='})]:
            row=copy.deepcopy(original);mutate(row);path.write_text(json.dumps(row))
            with self.assertRaises(m.proof.EvidenceError):self.b.check()
        path.write_text(json.dumps(original));self.b.close()

    def test_nonzero_bootstrap_can_only_cleanup_already_bound_resources(self):
        self.world.mode='bootstrap-fail'
        with self.assertRaisesRegex(m.proof.EvidenceError,'bootstrap'):self.b.start()
        self.b.close();self.assertTrue(self.b.closed)
        self.assertEqual(len([call for call in self.world.calls if '--bootstrap' in call]),1)

    def test_cleanup_consumes_same_overall_deadline_and_preserves_unknown(self):
        self.b.start();self.clock.value=self.deadline.end-0.05
        with self.assertRaises((m.proof.EvidenceError,m.proof.InfrastructureFailure)):self.b.close()
        self.assertFalse(self.b.closed);self.assertIsNotNone(self.world.container)

    def test_volume_drift_prevents_any_destructive_cleanup(self):
        self.b.start();self.world.volume['Labels']['foreign']='true';before=len(self.world.calls)
        with self.assertRaises(m.proof.EvidenceError):self.b.close()
        self.assertFalse(any('stop' in call or 'rm' in call for call in self.world.calls[before:]))


class CaptureFailureTests(unittest.TestCase):
    def test_real_stream_limit_refuses_and_reaps(self):
        with self.assertRaises(m.proof.InfrastructureFailure):
            m._build_capture([sys.executable,'-I','-S','-c','import sys;sys.stdout.write("x"*(17*1024*1024))'],
                m.common.scrubbed_env(),5,m._Deadline())

    def test_start_failure_is_fixed_refusal(self):
        with patch.object(m.subprocess,'Popen',side_effect=OSError('private synthetic detail')):
            with self.assertRaisesRegex(m.proof.InfrastructureFailure,'^admission-build-start$'):
                m._build_capture([sys.executable,'-I','-S','-c','pass'],m.common.scrubbed_env(),5,m._Deadline())


@unittest.skipUnless(os.name=='nt','Windows Job Object/pipe APIs')
class WindowsContainmentTests(unittest.TestCase):
    def setUp(self):
        import ctypes
        from ctypes import wintypes as w
        self.c=ctypes;self.w=w
        self.k=ctypes.WinDLL('kernel32',use_last_error=True)
        self.k.OpenProcess.argtypes=[w.DWORD,w.BOOL,w.DWORD];self.k.OpenProcess.restype=w.HANDLE
        self.k.WaitForSingleObject.argtypes=[w.HANDLE,w.DWORD];self.k.WaitForSingleObject.restype=w.DWORD
        self.k.CloseHandle.argtypes=[w.HANDLE];self.k.CloseHandle.restype=w.BOOL
        self.tmp=tempfile.TemporaryDirectory();self.addCleanup(self.tmp.cleanup)
        self.root=Path(self.tmp.name).resolve();self.pids=self.root/'owned-pids.json'
        self.handles=[];self.jobs=[];self.children=[];self.closed_counts=[]
        outer=self;realjob=m._WindowsJob;realpopen=subprocess.Popen
        class TrackedJob(realjob):
            def __init__(inner):
                super().__init__();outer.jobs.append(inner)
            def counts(inner):
                if not outer.handles and outer.pids.exists():
                    try: values=json.loads(outer.pids.read_bytes())
                    except (OSError,ValueError): values=[]
                    for pid in values:
                        handle=outer.k.OpenProcess(0x100000|0x1000,False,pid)
                        # On the normal-parent-exit case it may already have
                        # exited. The descendant remains alive until job teardown.
                        if handle: outer.handles.append(handle)
                return super().counts()
            def close(inner):
                if inner.handle: outer.closed_counts.append(inner.counts())
                return super().close()
        def launch(*args,**kwargs):
            self.assertEqual(kwargs['creationflags'],subprocess.CREATE_NO_WINDOW)
            self.assertFalse(kwargs['shell']);self.assertTrue(kwargs['close_fds'])
            child=realpopen(*args,**kwargs);self.children.append(child);return child
        for name,value in (('_WindowsJob',TrackedJob),):
            active=patch.object(m,name,value);active.start();self.addCleanup(active.stop)
        active=patch.object(m.subprocess,'Popen',side_effect=launch);active.start();self.addCleanup(active.stop)
        self.addCleanup(self.close_handles)

    def close_handles(self):
        for handle in self.handles:self.k.CloseHandle(handle)

    def command(self,mode):
        code=('import json,os,subprocess,sys,time;from pathlib import Path;'
            'c=subprocess.Popen([sys.executable,"-I","-S","-c","import time;time.sleep(30)"],'
            'creationflags=subprocess.CREATE_NO_WINDOW);'
            f'Path({str(self.pids)!r}).write_text(json.dumps([os.getpid(),c.pid]));')
        if mode=='timeout':code+='time.sleep(30)'
        elif mode=='overflow':code+='sys.stdout.write("x"*(17*1024*1024));sys.stdout.flush();time.sleep(30)'
        elif mode=='linger':code+='sys.exit(0)'
        return [sys.executable,'-I','-S','-B','-c',code]

    def assert_closed(self,*,spawned=True):
        self.assertEqual(len(self.children),1)
        self.assertIsNotNone(self.children[0].poll())
        self.assertTrue(self.children[0].stdout.closed);self.assertTrue(self.children[0].stderr.closed)
        self.assertTrue(all(job.handle is None for job in self.jobs))
        self.assertTrue(all(active==0 for total,active in self.closed_counts))
        if spawned:
            self.assertTrue(self.handles)
            self.assertTrue(any(total>=3 for total,active in self.closed_counts))
            for handle in self.handles:self.assertEqual(self.k.WaitForSingleObject(handle,0),0)

    def test_actual_descendant_timeout_kills_entire_owned_job_without_readers(self):
        threads={t.ident for t in threading.enumerate()};started=time.monotonic()
        with self.assertRaisesRegex(m.proof.InfrastructureFailure,'build-unknown'):
            m._build_capture(self.command('timeout'),m.common.scrubbed_env(),1,m._Deadline())
        self.assertLess(time.monotonic()-started,6)
        self.assert_closed();self.assertEqual({t.ident for t in threading.enumerate()},threads)

    def test_parent_success_with_lingering_descendant_is_refused_and_terminated(self):
        with self.assertRaisesRegex(m.proof.InfrastructureFailure,'build-descendants'):
            m._build_capture(self.command('linger'),m.common.scrubbed_env(),5,m._Deadline())
        self.assert_closed()

    def test_output_overflow_also_terminates_descendant_and_closes_pipes(self):
        with self.assertRaisesRegex(m.proof.InfrastructureFailure,'build-output-bound'):
            m._build_capture(self.command('overflow'),m.common.scrubbed_env(),5,m._Deadline())
        self.assert_closed()

    def test_self_assignment_failure_never_spawns_target(self):
        old=m._WINDOWS_LAUNCHER
        broken=old.replace('k.AssignProcessToJobObject(h,k.GetCurrentProcess())','k.AssignProcessToJobObject(None,k.GetCurrentProcess())')
        self.assertNotEqual(old,broken)
        with patch.object(m,'_WINDOWS_LAUNCHER',broken),self.assertRaisesRegex(m.proof.EvidenceError,'build-containment'):
            m._build_capture(self.command('timeout'),m.common.scrubbed_env(),5,m._Deadline())
        self.assertFalse(self.pids.exists());self.assert_closed(spawned=False)

    def test_parent_job_creation_failure_launches_nothing(self):
        with patch.object(m,'_WindowsJob',side_effect=m.proof.InfrastructureFailure('admission-build-containment')):
            with self.assertRaisesRegex(m.proof.InfrastructureFailure,'build-containment'):
                m._build_capture(self.command('timeout'),m.common.scrubbed_env(),5,m._Deadline())
        self.assertEqual(self.children,[]);self.assertFalse(self.pids.exists())

    def test_launcher_start_failure_closes_empty_job(self):
        with patch.object(m.subprocess,'Popen',side_effect=OSError('private')):
            with self.assertRaisesRegex(m.proof.InfrastructureFailure,'build-start'):
                m._build_capture(self.command('timeout'),m.common.scrubbed_env(),5,m._Deadline())
        self.assertFalse(self.pids.exists());self.assertEqual(self.closed_counts,[(0,0)])
        self.assertTrue(all(job.handle is None for job in self.jobs))

    def test_peek_treats_only_broken_pipe_as_eof(self):
        with tempfile.TemporaryFile() as stream:
            job=object.__new__(m._WindowsJob);job.w=self.w
            job.k=SimpleNamespace(PeekNamedPipe=lambda *args:False)
            job.c=SimpleNamespace(byref=self.c.byref,get_last_error=lambda:109)
            self.assertEqual(job.read(stream,100),b'')
            job.c.get_last_error=lambda:5
            with self.assertRaisesRegex(m.proof.InfrastructureFailure,'build-pipe'):job.read(stream,100)

    def test_fixed_environment_has_no_helper_search_or_inherited_overrides(self):
        config=self.root/'config';config.mkdir()
        with patch.dict(os.environ,{'PATH':'hostile','DOCKER_HOST':'hostile','DOCKER_AUTH_CONFIG':'secret',
                                   'BUILDX_GIT_INFO':'true','BUILDX_GIT_LABELS':'true'}):
            env=m._build_environment(config,self.root)
        self.assertEqual(env['DOCKER_CONFIG'],str(config));self.assertEqual(env['DOCKER_CONTEXT'],'default')
        self.assertEqual(env['BUILDX_GIT_INFO'],'false');self.assertEqual(env['BUILDX_GIT_LABELS'],'false')
        self.assertNotIn('DOCKER_HOST',env);self.assertNotIn('DOCKER_AUTH_CONFIG',env)
        self.assertEqual(Path(env['PATH']).name.lower(),'system32')
        original=Path.iterdir;system=Path(env['PATH'])
        def entries(path):
            return iter([path/'docker-credential-wincred.exe']) if path==system else original(path)
        with patch.object(Path,'iterdir',entries),self.assertRaisesRegex(m.proof.EvidenceError,'credential-helper-available'):
            m._build_environment(config,self.root)
        (self.root/'DOCKER-CREDENTIAL-wincred.EXE').write_bytes(b'not executed')
        with self.assertRaisesRegex(m.proof.EvidenceError,'credential-helper-available'):
            m._build_environment(config,self.root)


class ResolvedAdmissionTests(unittest.TestCase):
    """Real pure chain/material types, fake source/daemon/build command edges.

    This constructs synthetic adapter data; it is not signature verification.
    The rollback record, retained DB origin and actual image source differ.
    """
    @classmethod
    def setUpClass(cls):
        r=m.record_resolver;root=Path(__file__).resolve().parents[2]
        cls.catalog_bytes={p:(root/p).read_bytes() for p in r.policy.SOURCE_PATHS}

    def setUp(self):
        self.f=AdmissionRoundtripTests('test_complete_four_builds_same_source_and_monotonic_shared_cap')
        self.f.setUp();self.addCleanup(self.f.doCleanups)
        self.r=m.record_resolver;self.resolution=self.projection()
        self.git_calls=[];original=m._Source.git;outer=self
        def git(source,args,*rest):
            outer.git_calls.append(args)
            if args[0]=='cat-file':raise AssertionError('previous recipe source operation already closed')
            return original(source,args,*rest)
        active=patch.object(m._Source,'git',git);active.start();self.addCleanup(active.stop)

    def projection(self):
        import test_ship_support as support
        r=self.r;boot=r.records.load_bootstrap();record='d'*40;origin='e'*40
        def source(sha):
            return r.policy.reviewed_v0_source(sha,tuple(r.policy.SourceBlob(p,self.catalog_bytes[p])
                                                       for p in r.policy.SOURCE_PATHS))
        facts=source(origin);candidate=source(self.f.candidate)
        first=support.manifest(kind='promote',sha=record,images=boot['images'],previous=boot['release'],
                               deployed_at='2026-10-05T00:00:00Z')
        middle=support.manifest(kind='promote',sha=origin,
            images={p:'sha256:'+hashlib.sha256(p.encode()).hexdigest() for p in m.common.COMPONENTS},
            previous=first['release'],deployed_at='2026-10-06T00:00:00Z')
        last=support.manifest(kind='rollback',sha=record,images=boot['images'],previous=middle['release'],
            rolled_back_from=middle['release'],deployed_at='2026-10-07T00:00:00Z')
        for doc in (middle,last):
            doc.update(schema_version=2,db_change='none',dormant=False,reversible=True,
                       fixed_forward_from=None,**facts.catalog._asdict())
            doc.update(old_server_ok=True,compat_run_id=38100000001,compat='ok',staging='passed')
        last.update(old_server_ok='unproven',compat_run_id=None,compat='bypassed',staging='bypassed')
        docs=(boot,first,middle,last);actual=(boot['sha'],boot['sha'],origin,boot['sha'])
        inputs=tuple(r.policy.RecordInput(m.common.canonical_file_bytes(doc),
                         m.sha(m.common.canonical_file_bytes(doc)),web) for doc,web in zip(docs,actual))
        chain=r.policy.normalize_chain(inputs,(r.policy.legacy_reader0(boot['sha']),facts),
                                       ((boot['sha'],record),(record,origin)))
        bindings=tuple(r.transport.VerifiedImages(doc['release'],doc['sha'],
            tuple((p,doc['images'][p]) for p in m.common.COMPONENTS),
            tuple((p,web) for p in m.common.COMPONENTS)) for doc,web in zip(docs,actual))
        selected=r._selection(chain,3)
        resolved=r.ResolvedChain(chain,r.transport.InventorySnapshot(1297344686,self.f.candidate,(),()),
                                 bindings,selected,selected)
        pins=tuple(sorted(dict(r.policy.V0_PINS)))
        material=r.CatalogMaterial(candidate.sha,tuple(r.policy.SourceBlob(p,self.catalog_bytes[p]) for p in pins),
            origin,'retained-live-v2',tuple(r.BlobObservation(p,self.catalog_bytes[p]) for p in pins))
        recipe=r.WebRecipe(boot['sha'],m._WEB_RECIPE,b'previous-recipe',m.sha(b'previous-recipe'))
        result=r.ForwardResolution(resolved,candidate,
            r.schema_change.PolicyClassification('none',False,(),(),(),()),b'workflow',m.sha(b'workflow'),
            boot['sha'],origin,material,recipe)
        old=self.f.rows.pop(self.f.previous_ref)
        self.f.previous_ref=m.common.IMAGE_REPOSITORY['web']+'@'+boot['images']['web']
        old['RepoDigests']=[self.f.previous_ref];old['Config']['Labels'][m.stack.SOURCE_LABEL]=boot['sha']
        self.f.rows[self.f.previous_ref]=old
        return result

    def admit(self,resolution=None):
        f=self.f
        return m._admit_resolved(f.root,self.resolution if resolution is None else resolution,
                                str(f.binary),f.config,f.work,f.deadline)

    def refuse_before_effects(self,value,code='admission-resolution'):
        with self.assertRaisesRegex(m.proof.EvidenceError,code):self.admit(value)
        self.assertEqual(self.f.calls,[]);self.assertEqual(self.f.builds,[])
        self.assertEqual(list(self.f.work.iterdir()),[])

    def test_rollback_manifest_origin_and_actual_web_remain_distinct(self):
        r=self.resolution;self.assertEqual(len({r.resolved.selected.record_sha,r.database_base_source,
                                               r.previous_web_source_sha}),3)
        result=self.admit();self.assertIs(result.seal,m._SEAL)
        self.assertEqual(result.previous.source_sha,r.previous_web_source_sha)
        self.assertEqual(result.previous.recipe_sha256,r.previous_recipe.sha256)
        self.assertEqual(result.previous.reference,self.f.previous_ref)
        self.assertEqual([p for p,_ in self.f.builds],['graph','controller','fixture','candidate'])
        self.assertEqual([s for _,s in self.f.builds],[3594,3494,3394,3294])
        self.assertTrue(all(b.source_sha==self.f.candidate for b in
                            (result.candidate,result.controller,result.graph,result.fixture)))
        self.assertTrue(result.receipt['cleanup_complete']);self.assertFalse(result.receipt['release_attestation'])
        self.assertTrue(self.git_calls);self.assertTrue(all(args[0]!='cat-file' for args in self.git_calls))

    def test_no_legacy_entry_duck_projection_or_arbitrary_recipe_argument(self):
        for value in (self.f.previous,SimpleNamespace(**self.resolution.__dict__) if hasattr(self.resolution,'__dict__')
                      else SimpleNamespace(candidate=self.resolution.candidate),{},True):
            with self.subTest(value=type(value)):self.refuse_before_effects(value)
        f=self.f
        with self.assertRaises(TypeError):
            m._admit_resolved(f.root,self.resolution,str(f.binary),f.config,f.work,f.deadline,recipe=b'foreign')
        self.assertEqual(self.f.calls,[])

    def test_source_material_must_match_candidate_and_exact_five_pins(self):
        r=self.resolution;mat=r.catalog_material;first=mat.candidate_blobs[0]
        changes=[replace(r,candidate=replace(r.candidate,mode='synthetic-policy')),
                 replace(r,catalog_material=replace(mat,candidate_sha='f'*40)),
                 replace(r,catalog_material=replace(mat,candidate_blobs=mat.candidate_blobs[:-1])),
                 replace(r,catalog_material=replace(mat,candidate_blobs=tuple(reversed(mat.candidate_blobs)))),
                 replace(r,catalog_material=replace(mat,candidate_blobs=(first._replace(raw=b'wrong'),)+mat.candidate_blobs[1:])),
                 replace(r,candidate=replace(r.candidate,artifacts=r.candidate.artifacts[:-1]))]
        for value in changes:
            with self.subTest(value=value.catalog_material.candidate_sha):self.refuse_before_effects(value)

    def test_recipe_fixed_path_bytes_hash_source_and_bound_are_all_required(self):
        r=self.resolution;recipe=r.previous_recipe
        for field,value in (('path','other.Dockerfile'),('raw',b''),('raw',b'changed'),('raw',None),
                            ('sha256','0'*64),('source_sha',r.resolved.selected.record_sha),
                            ('source_sha',r.database_base_source),('raw',b'x'*(4*m.runtime.MIB+1))):
            with self.subTest(field=field):
                self.refuse_before_effects(replace(r,previous_recipe=replace(recipe,**{field:value})))

    def test_selected_chain_and_attested_image_cross_bindings_cannot_be_substituted(self):
        r=self.resolution;resolved=r.resolved;selected=resolved.selected;binding=resolved.image_bindings[-1]
        changes=[replace(r,previous_web_source_sha=selected.record_sha),
                 replace(r,resolved=replace(resolved,selected=replace(selected,index=True))),
                 replace(r,resolved=replace(resolved,selected=replace(selected,record_sha='f'*40))),
                 replace(r,resolved=replace(resolved,latest=self.r._selection(resolved.chain,0))),
                 replace(r,resolved=replace(resolved,image_bindings=resolved.image_bindings[:-1]))]
        for altered in (replace(binding,record_sha='f'*40),replace(binding,release='prod-0000'),
                        replace(binding,images=tuple(reversed(binding.images))),
                        replace(binding,images=(('web',self.f.previous_ref),)+binding.images[1:]),
                        replace(binding,source_shas=(('web',selected.record_sha),)+binding.source_shas[1:])):
            changes.append(replace(r,resolved=replace(resolved,image_bindings=resolved.image_bindings[:-1]+(altered,))))
        for index,value in enumerate(changes):
            with self.subTest(index=index):self.refuse_before_effects(value)

    def test_loaded_previous_image_must_match_actual_source_and_optional_recipe_label(self):
        r=self.resolution;row=self.f.rows[self.f.previous_ref]
        row['Config']['Labels'][m.stack.SOURCE_LABEL]=r.resolved.selected.record_sha
        with self.assertRaisesRegex(m.proof.EvidenceError,'process-source-invalid'):self.admit()
        self.assertEqual(self.f.builds,[])

    def test_absent_historical_recipe_label_still_binds_captured_recipe(self):
        del self.f.rows[self.f.previous_ref]['Config']['Labels'][m.stack.RECIPE_LABEL]
        self.assertEqual(self.admit().previous.recipe_sha256,self.resolution.previous_recipe.sha256)

    def test_loaded_image_wrong_digest_refuses_before_build(self):
        self.f.rows[self.f.previous_ref]['RepoDigests']=['ghcr.io/foreign/web@sha256:'+'6'*64]
        with self.assertRaises(m.proof.EvidenceError):self.admit()
        self.assertEqual(self.f.builds,[])

    def test_present_wrong_recipe_label_refuses_before_build(self):
        self.f.rows[self.f.previous_ref]['Config']['Labels'][m.stack.RECIPE_LABEL]='0'*64
        with self.assertRaisesRegex(m.proof.EvidenceError,'process-source-invalid'):self.admit()
        self.assertEqual(self.f.builds,[])

    def test_exact_historical_selection_is_admitted_without_granting_rollback_policy(self):
        resolved=self.resolution.resolved
        earlier=self.r._selection(resolved.chain,1)
        chosen=replace(self.resolution,resolved=replace(resolved,selected=earlier))
        self.assertNotEqual(earlier.release,resolved.latest.release)
        with patch.object(m,'_verification_transport',side_effect=AssertionError('legacy bridge')), \
             patch.object(m.runtime.release_record,'git',side_effect=AssertionError('legacy Git')):
            result=self.admit(chosen)
        self.assertEqual(result.previous.source_sha,earlier.actual_web_source_sha)
        self.assertFalse(result.receipt['release_attestation'])

    def test_caller_deadline_is_not_reset_after_source_operation(self):
        self.f.clock.value+=3601
        with self.assertRaisesRegex(m.proof.InfrastructureFailure,'build-reserve'):self.admit()
        self.assertEqual(self.f.calls,[]);self.assertEqual(self.f.builds,[])

    def test_expired_deadline_refuses_before_source_export_or_work_creation(self):
        self.f.clock.value+=4501
        with self.assertRaisesRegex(m.proof.InfrastructureFailure,'deadline'):self.admit()
        self.assertEqual(self.f.calls,[]);self.assertEqual(list(self.f.work.iterdir()),[])

    def test_partial_build_failure_still_stops_without_retry_or_image_adoption(self):
        self.f.drift='controller-failure'
        with self.assertRaisesRegex(m.proof.EvidenceError,'build-failed'):self.admit()
        with self.assertRaises(m.proof.EvidenceError):self.admit()
        self.assertEqual([p for p,_ in self.f.builds],['graph','controller'])
        result=json.loads((self.f.work/('candidate-'+self.f.candidate)/'result.json').read_bytes())
        self.assertEqual(result['status'],'REFUSED_NO_RETRY_OR_IMAGE_ADOPTION')
        self.assertTrue(result['cleanup_complete'])

    def test_linux_cleanup_failure_still_suppresses_resolved_admission(self):
        class Backend:
            def __init__(self,*args):self.closed=False;self.name='compat-'+'9'*32
            def start(self):pass
            def check(self):pass
            def close(self):raise m.proof.InfrastructureFailure('admission-builder-ownership-unresolved')
            def summary(self):return {'closed':False}
        with patch.object(m,'_host_linux',return_value=True),patch.object(m,'_LinuxBuilder',Backend), \
             patch.object(m,'_LINUX_PLUGIN_SHA',m.sha(b'plugin')):
            with self.assertRaisesRegex(m.proof.InfrastructureFailure,'ownership-unresolved'):self.admit()
        self.assertEqual(len(self.f.builds),4)
        result=json.loads((self.f.work/('candidate-'+self.f.candidate)/'result.json').read_bytes())
        self.assertFalse(result['cleanup_complete']);self.assertEqual(result['status'],'REFUSED_NO_RETRY_OR_IMAGE_ADOPTION')


class RollbackAdmissionTests(unittest.TestCase):
    """Real controlled resolver/catalog checks, mocked image/build transport.

    The signed-record captures are synthetic. These tests exercise source and
    ownership composition without claiming signatures from a live service.
    """
    def setUp(self):
        self.f=AdmissionRoundtripTests('test_complete_four_builds_same_source_and_monotonic_shared_cap')
        self.f.setUp();self.addCleanup(self.f.doCleanups)
        self.git_calls=[];original=m._Source.git
        def git(source,args,*rest):
            self.git_calls.append(args)
            if args[0]=='cat-file':raise AssertionError('closed endpoint recipe must not reopen Git')
            return original(source,args,*rest)
        active=patch.object(m._Source,'git',git);active.start();self.addCleanup(active.stop)

    def prepare(self,**options):
        from test_catalog import rollback_resolution
        resolution=rollback_resolution(self,**options)
        f=self.f;f.candidate=resolution.producer.sha
        for iid in f.images.values():
            f.rows[iid]['Config']['Labels'][m.stack.SOURCE_LABEL]=f.candidate
        self.refs={}
        for role,selected,recipe in (
                ('target',resolution.resolved.selected,resolution.target_recipe),
                ('live',resolution.resolved.latest,resolution.live_recipe)):
            reference=m.common.IMAGE_REPOSITORY['web']+'@'+dict(selected.images)['web']
            self.refs[role]=reference
            # The same signed ref has the same loaded ID, independent of role.
            row=f.web(selected.actual_web_source_sha,'sha256:'+m.sha(reference.encode()),recipe.sha256)
            row['RepoDigests']=[reference];f.rows[reference]=row
        self.resolution=resolution
        return resolution

    def admit(self,resolution=None):
        f=self.f
        return m._admit_rollback_resolved(f.root,self.resolution if resolution is None else resolution,
                                        str(f.binary),f.config,f.work,f.deadline)

    def no_effects(self):
        self.assertEqual(self.f.calls,[]);self.assertEqual(self.f.builds,[])
        self.assertEqual(list(self.f.work.iterdir()),[])

    def test_two_signed_images_four_h_builds_and_receipt_keep_all_roles_distinct(self):
        r=self.prepare(rolled_back=True);result=self.admit()
        self.assertEqual(len({r.producer.sha,r.target_recipe.source_sha,r.live_recipe.source_sha,
                              r.requirements.live.origin_source.sha}),4)
        self.assertIs(type(result),m._AdmittedRollback);self.assertIs(result.seal,m._SEAL)
        self.assertFalse(isinstance(result,m._Admitted))
        self.assertEqual((result.target.source_sha,result.live.source_sha),
                         (r.target_recipe.source_sha,r.live_recipe.source_sha))
        self.assertNotEqual(result.target.reference,result.live.reference)
        self.assertEqual((result.target.recipe_sha256,result.live.recipe_sha256),
                         (r.target_recipe.sha256,r.live_recipe.sha256))
        self.assertEqual([role for role,_ in self.f.builds],['graph','controller','fixture','candidate'])
        self.assertEqual([seconds for _,seconds in self.f.builds],[3592,3492,3392,3292])
        for binding in (result.catalog_control,result.controller,result.graph,result.fixture):
            self.assertEqual(binding.source_sha,r.producer.sha)
        self.assertEqual(result.catalog_control.reference,result.catalog_control.image_id)
        self.assertEqual(result.receipt['roles']['candidate']['source'],r.producer.sha)
        self.assertEqual(result.receipt['source'],r.producer.sha)
        self.assertEqual(result.receipt['purpose'],'rollback-v0')
        self.assertFalse(result.receipt['release_attestation']);self.assertTrue(result.receipt['cleanup_complete'])
        self.assertEqual(result.receipt['signed_endpoints']['target']['reference'],result.target.reference)
        self.assertEqual(result.receipt['signed_endpoints']['live']['reference'],result.live.reference)
        self.assertTrue(self.git_calls);self.assertTrue(all(args[0]!='cat-file' for args in self.git_calls))
        with self.assertRaises(AttributeError):result.live=result.target

    def test_same_signed_tuple_pulls_once_but_validates_both_roles_and_retains_span(self):
        r=self.prepare(same_endpoint=True);span=r.requirements.span;calls=[]
        original=m.processes.OwnedProcesses._validate_image
        def validate(manager,role,binding,row):
            if binding.reference==self.refs['target']:calls.append(role)
            return original(manager,role,binding,row)
        with patch.object(m.processes.OwnedProcesses,'_validate_image',validate):result=self.admit()
        self.assertEqual(result.target,result.live)
        self.assertEqual(calls,['previous','candidate'])
        self.assertEqual([a[-1] for a in self.f.calls if a[5:7]==['image','pull']],
                         [self.refs['target'],m.runtime.POSTGRES,m.runtime.REDIS])
        self.assertEqual(sum(a[5:8]==['image','inspect',self.refs['target']] for a in self.f.calls),2)
        self.assertEqual(r.requirements.span,span);self.assertEqual(len(span),4)
        self.assertNotEqual(r.resolved.selected.release,r.resolved.latest.release)
        self.assertNotEqual(r.requirements.live.origin_source.sha,result.live.source_sha)

    def test_distinct_signed_references_are_both_pulled_and_rechecked(self):
        self.prepare();self.admit()
        self.assertEqual([a[-1] for a in self.f.calls if a[5:7]==['image','pull']],
                         [self.refs['target'],self.refs['live'],m.runtime.POSTGRES,m.runtime.REDIS])
        for ref in self.refs.values():
            self.assertEqual(sum(a[5:8]==['image','inspect',ref] for a in self.f.calls),2)

    def test_same_digest_conflicting_source_or_recipe_refuses_before_source_or_pull(self):
        self.prepare(same_endpoint=True);bound=m._resolved_rollback(self.resolution);f=self.f
        for field,value in (('source_sha','f'*40),('recipe_sha256','f'*64)):
            changed=replace(bound,live=replace(bound.live,**{field:value}))
            with self.subTest(field=field),patch.object(m,'_Source',side_effect=AssertionError('source effect')), \
                 self.assertRaisesRegex(m.proof.EvidenceError,'rollback-image-conflict'):
                m._admit_core(f.root,None,f.candidate,str(f.binary),f.config,f.work,f.deadline,rollback=changed)
        self.no_effects()

    def test_closed_core_rejects_normal_previous_inputs_or_wrong_h(self):
        self.prepare();bound=m._resolved_rollback(self.resolution);f=self.f
        for previous,resolved,candidate in ((f.previous,None,f.candidate),(None,bound.target,f.candidate),
                                            (None,None,'f'*40)):
            with self.subTest(candidate=candidate),patch.object(m,'_Source',side_effect=AssertionError('source effect')), \
                 self.assertRaisesRegex(m.proof.EvidenceError,'rollback-input'):
                m._admit_core(f.root,previous,candidate,str(f.binary),f.config,f.work,f.deadline,
                              resolved_previous=resolved,rollback=bound)
        self.no_effects()

    def test_typed_chain_image_source_and_recipe_tampering_refuse_before_effects(self):
        r=self.prepare();resolved=r.resolved;idx=resolved.selected.index;binding=resolved.image_bindings[idx]
        altered_binding=replace(binding,source_shas=tuple((p,r.producer.sha if p=='web' else value)
                                                        for p,value in binding.source_shas))
        changes=[{},SimpleNamespace(producer=r.producer),
                 replace(r,workflow=r.workflow+b' '),
                 replace(r,materials=r.materials[:-1]),
                 replace(r,target_recipe=replace(r.target_recipe,sha256='f'*64)),
                 replace(r,live_recipe=replace(r.live_recipe,source_sha=r.producer.sha)),
                 replace(r,resolved=replace(resolved,image_bindings=resolved.image_bindings[:idx]+
                                            (altered_binding,)+resolved.image_bindings[idx+1:]))]
        for value in changes:
            with self.subTest(kind=type(value).__name__),self.assertRaises(m.proof.EvidenceError):self.admit(value)
            self.no_effects()

    def test_loaded_live_wrong_source_refuses_before_any_build(self):
        r=self.prepare();self.f.rows[self.refs['live']]['Config']['Labels'][m.stack.SOURCE_LABEL]=r.producer.sha
        with self.assertRaisesRegex(m.proof.EvidenceError,'process-source-invalid'):self.admit()
        self.assertEqual(self.f.builds,[])

    def test_loaded_live_wrong_digest_refuses_before_any_build(self):
        self.prepare();self.f.rows[self.refs['live']]['RepoDigests']=[self.refs['target']]
        with self.assertRaises(m.proof.EvidenceError):self.admit()
        self.assertEqual(self.f.builds,[])

    def test_loaded_target_wrong_present_recipe_refuses_before_any_build(self):
        self.prepare();self.f.rows[self.refs['target']]['Config']['Labels'][m.stack.RECIPE_LABEL]='f'*64
        with self.assertRaisesRegex(m.proof.EvidenceError,'process-source-invalid'):self.admit()
        self.assertEqual(self.f.builds,[])

    def test_historical_recipe_label_absence_keeps_captured_recipe_and_actual_source(self):
        r=self.prepare(bootstrap_image=True)
        del self.f.rows[self.refs['target']]['Config']['Labels'][m.stack.RECIPE_LABEL]
        result=self.admit()
        self.assertNotEqual(r.resolved.selected.record_sha,result.target.source_sha)
        self.assertEqual(result.target.source_sha,r.target_recipe.source_sha)
        self.assertEqual(result.target.recipe_sha256,r.target_recipe.sha256)

    def test_live_image_drift_after_all_builds_refuses_before_admission(self):
        self.prepare();original=self.f.capture
        def capture(args,*rest,**kwargs):
            value=original(args,*rest,**kwargs)
            if args[0]==str(self.f.plugin) and len(self.f.builds)==4:
                self.f.rows[self.refs['live']]['Id']='sha256:'+'f'*64
            return value
        with patch.object(m,'_build_capture',capture), \
             self.assertRaisesRegex(m.proof.EvidenceError,'infrastructure-image-changed'):self.admit()
        self.assertEqual(len(self.f.builds),4)

    def test_expired_and_consumed_outer_budget_never_gets_fresh_allowance(self):
        self.prepare();self.f.clock.value+=4501
        with self.assertRaisesRegex(m.proof.InfrastructureFailure,'deadline'):self.admit()
        self.no_effects()

    def test_endpoint_pulls_consume_the_single_aggregate_build_cap(self):
        self.prepare();self.f.clock.value+=3593
        with self.assertRaisesRegex(m.proof.InfrastructureFailure,'build-reserve'):self.admit()
        self.assertEqual(self.f.builds,[])
        self.assertLessEqual(len([a for a in self.f.calls if a[5:7]==['image','pull']]),4)

    def test_partial_build_stops_once_and_preserves_h_diagnostics(self):
        self.prepare();self.f.drift='controller-failure'
        with self.assertRaises(m._BuildFailure):self.admit()
        with self.assertRaises(m.proof.EvidenceError):self.admit()
        self.assertEqual([role for role,_ in self.f.builds],['graph','controller'])
        receipt=json.loads((self.f.work/('candidate-'+self.f.candidate)/'result.json').read_bytes())
        self.assertEqual(receipt['source'],self.resolution.producer.sha)
        self.assertEqual(receipt['status'],'REFUSED_NO_RETRY_OR_IMAGE_ADOPTION')
        self.assertTrue(receipt['cleanup_complete'])

    def test_linux_has_one_builder_and_cleanup_before_return(self):
        self.prepare();objects=[];outer=self
        class Backend:
            def __init__(self,*args):self.closed=False;self.name='compat-'+'9'*32;objects.append(self)
            def start(self):outer.f.clock.value+=10
            def check(self):pass
            def close(self):self.closed=True;outer.f.clock.value+=5
            def summary(self):return {'closed':self.closed}
        with patch.object(m,'_host_linux',return_value=True),patch.object(m,'_LinuxBuilder',Backend), \
             patch.object(m,'_LINUX_PLUGIN_SHA',m.sha(b'plugin')):result=self.admit()
        self.assertEqual(len(objects),1);self.assertTrue(objects[0].closed)
        self.assertTrue(result.receipt['cleanup_complete']);self.assertEqual(len(self.f.builds),4)

    def test_cleanup_completion_cannot_reset_overall_deadline(self):
        self.prepare();outer=self;events=[]
        class Backend:
            def __init__(self,*args):self.closed=False;self.name='compat-'+'9'*32
            def start(self):pass
            def check(self):pass
            def close(self):self.closed=True;events.append('close');outer.f.clock.value+=4500
            def summary(self):return {'closed':self.closed}
        with patch.object(m,'_host_linux',return_value=True),patch.object(m,'_LinuxBuilder',Backend), \
             patch.object(m,'_LINUX_PLUGIN_SHA',m.sha(b'plugin')), \
             self.assertRaisesRegex(m.proof.InfrastructureFailure,'deadline'):self.admit()
        self.assertEqual(events,['close']);self.assertEqual(len(self.f.builds),4)
        receipt=json.loads((self.f.work/('candidate-'+self.f.candidate)/'result.json').read_bytes())
        self.assertTrue(receipt['cleanup_complete'])
        self.assertEqual(receipt['status'],'REFUSED_NO_RETRY_OR_IMAGE_ADOPTION')

    def test_cleanup_refusal_keeps_original_build_failure_and_never_returns_images(self):
        self.prepare();self.f.drift='controller-failure';events=[]
        class Backend:
            def __init__(self,*args):self.closed=False;self.name='compat-'+'9'*32
            def start(self):events.append('start')
            def check(self):pass
            def close(self):events.append('close');raise m.proof.InfrastructureFailure('admission-builder-ownership-unresolved')
            def summary(self):return {'closed':False}
        with patch.object(m,'_host_linux',return_value=True),patch.object(m,'_LinuxBuilder',Backend), \
             patch.object(m,'_LINUX_PLUGIN_SHA',m.sha(b'plugin')):
            with self.assertRaises(m.proof.InfrastructureFailure) as caught:self.admit()
            with self.assertRaises(m.proof.EvidenceError):self.admit()
        self.assertIs(type(caught.exception.__cause__),m._BuildFailure)
        self.assertFalse(m._BuildFailure._public(caught.exception.__cause__)['cleanup_complete'])
        self.assertEqual(events,['start','close']);self.assertEqual(len(self.f.builds),2)


class BuildProgressTests(unittest.TestCase):
    @staticmethod
    def expire(capture, clock, args, env, seconds, deadline, **kwargs):
        # Real capture/timeout/finally; only the process and OS edges are fake.
        class Pipe:
            def fileno(self):return 10
            def close(self):pass
        child=SimpleNamespace(stdout=Pipe(),stderr=Pipe(),pid=123,
                              poll=lambda:None,wait=lambda **kw:-9)
        def start(*a,**kw):
            clock.value+=seconds+1
            return child
        native=SimpleNamespace(name='posix',set_blocking=lambda *a:None,killpg=lambda *a:None)
        with patch.object(m,'os',native),patch.object(m,'signal',SimpleNamespace(SIGKILL=9)),patch.object(m.subprocess,'Popen',side_effect=start):
            return capture(args,env,seconds,deadline,**kwargs)

    def fixture(self):
        value=AdmissionRoundtripTests('test_complete_four_builds_same_source_and_monotonic_shared_cap')
        value.setUp();self.addCleanup(value.doCleanups)
        return value

    def test_progress_uses_only_existing_clock_samples_and_preserves_budget(self):
        calls=[];clock=Clock()
        def sample():calls.append(clock.value);return clock.value
        deadline=m._Deadline(clock=sample);end=deadline.end
        clock.value+=20;deadline.remaining();count=len(calls)
        m._BuildProgress.mark(deadline,'source-inputs')
        m._BuildProgress.mark(deadline,'role-build','graph')
        m._BuildProgress.capture(deadline,30)
        self.assertIsNone(m._BuildProgress.public(deadline))
        self.assertEqual(len(calls),count)
        clock.value+=31;deadline.remaining();count=len(calls)
        m._BuildProgress.failed(deadline)
        m._BuildProgress.mark(deadline,'builder-cleanup')
        m._BuildProgress.finish_cleanup(deadline,True)
        value=m._BuildProgress.public(deadline)
        self.assertEqual(len(calls),count);self.assertEqual(deadline.end,end)
        self.assertEqual((value['stage'],value['role'],value['elapsed_seconds']),('role-build','graph',51))
        self.assertEqual((value['capture_elapsed_seconds'],value['capture_cap_seconds']),(31,30))
        self.assertEqual(value['pre_admission_end_seconds'],20)
        self.assertEqual(value['remaining_seconds'],m._TOTAL-51)
        self.assertEqual(value['build_remaining_seconds'],m._TOTAL-m._EXPERIMENT_MIN-m._CLEANUP-51)

    def test_real_capture_unknown_identifies_each_true_role_without_adopting_iid(self):
        capture=m._build_capture
        for target in m._PROGRESS_ROLES:
            with self.subTest(role=target):
                f=self.fixture();original=f.capture
                def edge(args,env,seconds,deadline,**kwargs):
                    stage,role,*_=deadline._build_progress.active
                    if (stage,role)==('role-build',target):
                        return self.expire(capture,f.clock,args,env,seconds,deadline,**kwargs)
                    return original(args,env,seconds,deadline,**kwargs)
                with patch.object(m,'_build_capture',side_effect=edge),self.assertRaises(m.proof.InfrastructureFailure) as caught:
                    f.admit()
                self.assertIs(type(caught.exception),m.proof.InfrastructureFailure)
                self.assertEqual(caught.exception.args,('admission-build-unknown',))
                value=m._BuildProgress.public(f.deadline)
                self.assertEqual((value['stage'],value['role']),('role-build',target))
                self.assertEqual(value['completed_roles'],list(m._PROGRESS_ROLES[:m._PROGRESS_ROLES.index(target)]))
                self.assertEqual([r['role'] for r in value['role_boundaries']],value['completed_roles'])
                receipt=json.loads((f.work/('candidate-'+f.candidate)/'result.json').read_bytes())
                self.assertEqual(receipt['failure_code'],'admission-build-unknown')
                self.assertNotIn('image_id',receipt['roles'][target])
                self.assertTrue(value['cleanup_complete'])
                with self.assertRaises(m.proof.EvidenceError):f.admit()
                self.assertEqual(len(f.builds),m._PROGRESS_ROLES.index(target))
                f.doCleanups()

    def test_real_capture_pull_and_final_checks_are_not_reported_as_role_builds(self):
        capture=m._build_capture
        for target in ('engine-check','pull','pull-check','final-checks'):
            with self.subTest(stage=target):
                f=self.fixture();original=f.capture
                def edge(args,env,seconds,deadline,**kwargs):
                    if deadline._build_progress.active[0]==target:
                        return self.expire(capture,f.clock,args,env,seconds,deadline,**kwargs)
                    return original(args,env,seconds,deadline,**kwargs)
                with patch.object(m,'_build_capture',side_effect=edge),self.assertRaises(m.proof.InfrastructureFailure) as caught:f.admit()
                self.assertEqual(caught.exception.args,('admission-build-unknown',))
                value=m._BuildProgress.public(f.deadline)
                self.assertEqual(value['stage'],target)
                self.assertEqual(value['role'],'previous' if target.startswith('pull') else 'none')
                self.assertEqual(len(value['completed_roles']),4 if target=='final-checks' else 0)
                f.doCleanups()

    def test_backend_bootstrap_and_cleanup_capture_keep_exact_closed_stage(self):
        capture=m._build_capture
        for stage in ('builder-start','builder-create','builder-bootstrap','builder-check','builder-cleanup'):
            with self.subTest(stage=stage):
                clock=Clock();deadline=m._Deadline(clock=clock)
                m._BuildProgress.mark(deadline,stage)
                with self.assertRaises(m.proof.InfrastructureFailure) as caught:
                    self.expire(capture,clock,['synthetic'],{},30,deadline)
                self.assertEqual(caught.exception.args,('admission-build-unknown',))
                value=m._BuildProgress.public(deadline)
                self.assertEqual((value['stage'],value['role']),(stage,'none'))
                self.assertIsNone(value['cleanup_complete'])

    def test_original_failure_survives_later_backend_cleanup_refusal(self):
        capture=m._build_capture;f=self.fixture();original=f.capture
        class Backend:
            def __init__(self,*args):self.closed=False;self.name='compat-'+'9'*32
            def start(self):pass
            def check(self):pass
            def close(self):raise m.proof.InfrastructureFailure('admission-builder-ownership-unresolved')
            def summary(self):return {'closed':False}
        def edge(args,env,seconds,deadline,**kwargs):
            if deadline._build_progress.active[:2]==('role-build','graph'):
                return self.expire(capture,f.clock,args,env,seconds,deadline,**kwargs)
            return original(args,env,seconds,deadline,**kwargs)
        with patch.object(m,'_host_linux',return_value=True),patch.object(m,'_LinuxBuilder',Backend), \
             patch.object(m,'_LINUX_PLUGIN_SHA',m.sha(b'plugin')),patch.object(m,'_build_capture',side_effect=edge), \
             self.assertRaises(m.proof.InfrastructureFailure) as caught:f.admit()
        self.assertEqual(caught.exception.args,('admission-builder-ownership-unresolved',))
        self.assertEqual(caught.exception.__cause__.args,('admission-build-unknown',))
        value=m._BuildProgress.public(f.deadline)
        self.assertEqual((value['stage'],value['role']),('role-build','graph'))
        self.assertFalse(value['cleanup_complete']);self.assertEqual(f.builds,[])

    def test_invalid_or_foreign_progress_never_formats_private_state(self):
        class Foreign:
            def __getattribute__(self,name):raise AssertionError('foreign accessor')
        self.assertIsNone(m._BuildProgress.public(Foreign()))
        clock=Clock();deadline=m._Deadline(clock=clock)
        m._BuildProgress.mark(deadline,'role-build','graph');m._BuildProgress.capture(deadline,30)
        clock.value+=31;deadline.remaining();m._BuildProgress.failed(deadline)
        original=deadline._build_progress.failure
        for index,value in ((0,'PRIVATE_TOKEN'),(1,'https://private/'),(2,float('nan')),
                            (5,True),(8,('PRIVATE_SQL',)),(9,-1),(10,(('graph',0,1),))):
            with self.subTest(index=index):
                parts=list(original);parts[index]=value;deadline._build_progress.failure=tuple(parts)
                self.assertIsNone(m._BuildProgress.public(deadline))
        deadline._build_progress=Foreign()
        self.assertIsNone(m._BuildProgress.public(deadline))


if __name__=='__main__':unittest.main()

import { diagnoseUploadedRimeDirectory } from '../agents/chat/_uploads';
import { difySandbox } from './sandbox';

const sandbox = difySandbox(process.env);
const probe = await diagnoseUploadedRimeDirectory(
  [{ path: 'default.custom.yaml', content: 'patch:\n\tmenu/page_size: 5' }],
  sandbox, 'deployment-probe',
);
const result = probe?.report.sandbox;
const files = result?.results as { files?: { patch_lines?: number[]; tab_lines?: number[] }[] } | undefined;
if (!result?.ok || files?.files?.[0]?.patch_lines?.[0] !== 1 || files.files[0].tab_lines?.[0] !== 2) {
  throw new Error('Dify Sandbox did not return the expected YAML diagnostic');
}
console.log('Dify Sandbox OK: patch at line 1, tab at line 2');

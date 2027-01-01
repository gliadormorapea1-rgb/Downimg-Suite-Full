import test from 'node:test';
import assert from 'node:assert/strict';
import {
  isPrivateIpAddress,
  validatePublicUrlSyntax,
  sanitizeArchiveName,
  sanitizeSegment,
  safeResolveWithin,
} from './security';

test('blocks IPv4 special-purpose and documentation networks', () => {
  for (const ip of [
    '0.0.0.0', '10.0.0.1', '100.64.0.1', '127.0.0.1',
    '169.254.169.254', '172.16.0.1', '192.0.0.8',
    '192.0.2.10', '192.88.99.1', '192.168.1.1',
    '198.18.0.1', '198.51.100.10', '203.0.113.10',
    '224.0.0.1', '255.255.255.255',
  ]) {
    assert.equal(isPrivateIpAddress(ip), true, ip);
  }
});

test('blocks IPv6 local, multicast, mapped-private and documentation addresses', () => {
  for (const ip of [
    '::', '::1', 'fc00::1', 'fd12:3456::1', 'fe80::1', 'fe81::1', 'fe8f::1', 'fea0::1', 'febf::1',
    'ff02::1', '::ffff:127.0.0.1', '::ffff:192.168.1.2',
    '2001:db8::1',
  ]) {
    assert.equal(isPrivateIpAddress(ip), true, ip);
  }
  assert.equal(isPrivateIpAddress('2606:4700:4700::1111'), false);
  assert.equal(isPrivateIpAddress('192.0.1.1'), false);
});

test('rejects non-web protocols, embedded credentials and local suffixes', () => {
  for (const url of [
    'file:///etc/passwd',
    'ftp://example.com/file',
    'http://user:pass@example.com/',
    'http://router.local/',
    'https://service.internal/',
    'http://127.0.0.1/',
  ]) {
    assert.equal(validatePublicUrlSyntax(url).valid, false, url);
  }
  assert.equal(validatePublicUrlSyntax('https://example.com/path#fragment').valid, true);
});

test('sanitizes archive path segments and blocks traversal', () => {
  assert.equal(sanitizeArchiveName('../../My Archive'), 'My_Archive');
  assert.equal(sanitizeSegment('../private'), 'private');
  assert.throws(() => safeResolveWithin('/tmp/archive', '..', 'outside'));
  assert.equal(safeResolveWithin('/tmp/archive', 'images', 'photo.jpg'), '/tmp/archive/images/photo.jpg');
});

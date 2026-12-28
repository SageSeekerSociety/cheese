// 头像上传前先缩到够用的大小：手机随手拍的一张有好几 MB，而头像最大只画到几十像素，
// 不该让人自己去压。动图缩了就不动了，原样传；浏览器解不开的也原样传，由服务端说行不行。

/** 屏幕上最大的头像按三倍像素密度也够清楚。 */
const EDGE = 512

async function isAnimated(file: File): Promise<boolean> {
  if (file.type === 'image/gif') return true
  if (file.type !== 'image/webp' && file.type !== 'image/png') return false
  const head = new TextDecoder('latin1').decode(await file.slice(0, 64 * 1024).arrayBuffer())
  return head.includes(file.type === 'image/webp' ? 'ANIM' : 'acTL')
}

export async function shrinkAvatar(file: File): Promise<File> {
  try {
    if (await isAnimated(file)) return file
    const image = await createImageBitmap(file)
    const scale = Math.min(1, EDGE / Math.min(image.width, image.height))
    const canvas = document.createElement('canvas')
    canvas.width = Math.round(image.width * scale)
    canvas.height = Math.round(image.height * scale)
    const pen = canvas.getContext('2d')
    if (!pen) return file
    pen.imageSmoothingQuality = 'high'
    pen.drawImage(image, 0, 0, canvas.width, canvas.height)
    image.close()
    const blob = await new Promise<Blob | null>((done) => canvas.toBlob(done, file.type, 0.9))
    return blob && blob.size < file.size ? new File([blob], file.name, { type: blob.type }) : file
  } catch {
    return file
  }
}
